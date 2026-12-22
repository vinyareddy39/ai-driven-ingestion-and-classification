"""Hybrid PII extraction combining universal GLiNER NER, pattern detection, deduplication, and evidence tracing."""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from app.core.interfaces import OCRResult
from app.core.extraction.entity_relationships import deduplicate_entities, group_entities_by_person_and_role
from app.core.extraction.evidence_mapper import attach_traceable_evidence
from app.core.extraction.gliner_provider import (
    GLiNERProvider,
    _extract_preceding_line_label,
    _is_non_pii_or_label,
)

logger = logging.getLogger("core.extraction.pii")

_UNLABELED_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
_UNLABELED_PHONE_RE = re.compile(r"(?:\+?\d{1,3}[\s\-]?)?(?:\(?\d{3}\)?[\s\-]?\d{3}[\s\-]?\d{4}|\b\d{5}[\s\-]?\d{5}\b)")
_UNLABELED_AADHAAR_RE = re.compile(r"\b[2-9]\d{3}[\s\-]?\d{4}[\s\-]?\d{4}\b")
_UNLABELED_PAN_RE = re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b")
_UNLABELED_SSN_RE = re.compile(r"\b(?!000|666|9\d{2})\d{3}-\d{2}-\d{4}\b")
_UNLABELED_IFSC_RE = re.compile(r"\b[A-Z]{4}0[A-Z0-9]{6}\b")
_UNLABELED_IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b")

_NON_PERSONAL_FIELD_LABELS = re.compile(
    r"^(?:department|dept|joining\s+date|date\s+of\s+joining|issue\s+date|expiry\s+date|due\s+date|invoice\s+date|date|"
    r"title|heading|section|document\s+type|company|vendor|store|branch|purpose|status|"
    r"amount|total|subtotal|tax|balance|qty|quantity|price|invoice\s*(?:no|number)?|po\s*number|order\s*number)$",
    re.IGNORECASE,
)
_PERSONAL_FIELD_LABEL_MAP = (
    ("emergency contact phone", "Contact"),
    ("emergency contact name", "Identity"),
    ("emergency contact", "Relationships"),
    ("employee name", "Identity"),
    ("full name", "Identity"),
    ("name", "Identity"),
    ("employee id", "IDs"),
    ("aadhaar", "IDs"),
    ("pan", "IDs"),
    ("passport", "IDs"),
    ("voter", "IDs"),
    ("ifsc", "Financial"),
    ("bank account", "Financial"),
    ("account", "Financial"),
    ("email", "Contact"),
    ("phone", "Contact"),
    ("mobile", "Contact"),
    ("address", "Address"),
    ("dob", "Identity"),
    ("date of birth", "Identity"),
)


def _fallback_mask(value: str) -> str:
    val = str(value or "").strip()
    if len(val) <= 4:
        return "*" * len(val)
    if "@" in val:
        local, dom = val.split("@", 1)
        return f"{local[:2]}***@{dom}"
    return f"{val[:2]}{'*' * max(2, len(val) - 4)}{val[-2:]}"


def _build_page_spans(pages_text: Optional[Dict[int, str]]) -> Tuple[str, List[Tuple[int, int, int]]]:
    if not pages_text:
        return "", []
    parts: List[str] = []
    spans: List[Tuple[int, int, int]] = []
    cursor = 0
    for page_num in sorted(pages_text.keys()):
        txt = str(pages_text[page_num] or "")
        start = cursor
        end = start + len(txt)
        spans.append((start, end, int(page_num)))
        parts.append(txt)
        cursor = end + 1  # +1 for '\n' separator
    return "\n".join(parts), spans


def _resolve_page(offset: int, page_spans: List[Tuple[int, int, int]], default_page: int = 1) -> int:
    for start, end, page_num in page_spans:
        if start <= offset <= end:
            return page_num
    return default_page


def _classify_field_as_personal(
    label: str,
    value: str,
    gliner: Optional[GLiNERProvider] = None,
) -> Optional[Dict[str, Any]]:
    """Return PII metadata dict if a key-value field is genuinely personal info, else None."""
    lbl = re.sub(r"\s+", " ", (label or "").strip()).rstrip(":").strip().lower()
    val = (value or "").strip()
    if not lbl or not val or _NON_PERSONAL_FIELD_LABELS.match(lbl):
        return None
    if _is_non_pii_or_label(val, line_label=lbl):
        return None
    for kw, cat in _PERSONAL_FIELD_LABEL_MAP:
        if kw in lbl:
            return {"category": cat, "entity_type": lbl, "confidence": None}
    if _UNLABELED_EMAIL_RE.fullmatch(val):
        return {"category": "Contact", "entity_type": "email address", "confidence": 0.92}
    if _UNLABELED_PAN_RE.fullmatch(val) or _UNLABELED_AADHAAR_RE.fullmatch(val) or _UNLABELED_SSN_RE.fullmatch(val):
        return {"category": "IDs", "entity_type": "government id", "confidence": 0.90}
    if _UNLABELED_IFSC_RE.fullmatch(val) or _UNLABELED_IBAN_RE.fullmatch(val):
        return {"category": "Financial", "entity_type": "bank identifier", "confidence": 0.88}

    # Contextual GLiNER evaluation for unfamiliar field names across any profession, role, or format
    if gliner is not None:
        try:
            probe_text = f"{label.strip()}: {val}"
            ents = gliner.predict_entities(probe_text, threshold=0.45)
            for ent in ents:
                ev = str(ent.get("value") or "").strip().lower()
                if ev and (ev in val.lower() or val.lower() in ev):
                    return {
                        "category": ent.get("personal_category") or "Identity",
                        "entity_type": ent.get("entity_type") or lbl,
                        "confidence": ent.get("confidence"),
                    }
        except Exception:
            pass
    return None


def _extract_unlabeled_pattern_pii(text: str) -> List[Dict[str, Any]]:
    found: List[Dict[str, Any]] = []
    if not text:
        return found

    def _add_match(m: re.Match, default_label: str, entity_type: str, cat: str, conf: float, val_override: Optional[str] = None) -> None:
        val = (val_override or m.group(0)).strip()
        line_lbl = _extract_preceding_line_label(text, m.start())
        found.append({
            "label": line_lbl or default_label,
            "original_label": line_lbl or None,
            "entity_type": entity_type,
            "value": val,
            "original_value": val,
            "personal_category": cat,
            "confidence": conf,
            "start": m.start(),
            "end": m.end(),
            "source": "pattern_unlabeled",
        })

    for m in _UNLABELED_EMAIL_RE.finditer(text):
        _add_match(m, "Email", "email address", "Contact", 0.92)
    for m in _UNLABELED_PAN_RE.finditer(text):
        _add_match(m, "PAN Number", "pan card number", "IDs", 0.90)
    for m in _UNLABELED_SSN_RE.finditer(text):
        _add_match(m, "SSN", "social security number", "IDs", 0.90)
    for m in _UNLABELED_AADHAAR_RE.finditer(text):
        _add_match(m, "Aadhaar Number", "aadhaar number", "IDs", 0.85)
    for m in _UNLABELED_IFSC_RE.finditer(text):
        _add_match(m, "IFSC Code", "ifsc or swift code", "Financial", 0.88)
    for m in _UNLABELED_IBAN_RE.finditer(text):
        _add_match(m, "IBAN", "iban", "Financial", 0.86)
    for m in _UNLABELED_PHONE_RE.finditer(text):
        digits = re.sub(r"\D", "", m.group(0))
        if 10 <= len(digits) <= 13:
            _add_match(m, "Phone Number", "phone number", "Contact", 0.82)
    return found


class HybridPIIExtractor:
    def extract_and_enrich(
        self,
        existing_fields: List[Dict[str, Any]],
        full_text: str,
        ocr_result: Optional[OCRResult],
        document_id: str,
        ocr_provider: str = "tesseract",
        ocr_confidence: float = 0.0,
        pages_text: Optional[Dict[int, str]] = None,
    ) -> Dict[str, Any]:
        joined_pages, page_spans = _build_page_spans(pages_text)
        effective_text = joined_pages if (joined_pages and not (full_text or "").strip()) else (full_text or joined_pages)
        if pages_text and not page_spans:
            _, page_spans = _build_page_spans(pages_text)

        gliner: Optional[GLiNERProvider] = None
        try:
            gliner = GLiNERProvider.get_singleton()
        except Exception:
            gliner = None

        combined: List[Dict[str, Any]] = []
        known_labels = set()
        for f in (existing_fields or []):
            item = dict(f)
            lbl = str(item.get("label") or "").strip().rstrip(":").strip()
            val = str(item.get("value") or "").strip()
            if lbl:
                known_labels.add(lbl.lower())
            if not item.get("is_personal") and lbl and val:
                inferred = _classify_field_as_personal(lbl, val, gliner=gliner)
                if inferred:
                    item["is_personal"] = True
                    item["personal_category"] = item.get("personal_category") or inferred["category"]
                    item["entity_type"] = item.get("entity_type") or inferred["entity_type"]
            elif item.get("is_personal") and _NON_PERSONAL_FIELD_LABELS.match(lbl):
                item["is_personal"] = False
            if item.get("is_personal"):
                item.setdefault("original_label", lbl or None)
                item.setdefault("original_value", val)
                item["is_sensitive"] = True
                if not item.get("masked_value"):
                    item["masked_value"] = _fallback_mask(val)
            combined.append(item)

        def _is_label_or_known_noise(val_str: str, line_label: str = "") -> bool:
            v_clean = re.sub(r"\s+", " ", (val_str or "").strip()).rstrip(":").strip()
            if not v_clean:
                return True
            if v_clean.lower() in known_labels:
                return True
            return _is_non_pii_or_label(v_clean, effective_text, line_label=line_label)

        if gliner is not None and effective_text.strip():
            try:
                gliner_ents = gliner.predict_entities(effective_text)
                logger.info(f"HybridPIIExtractor GLiNER executed={gliner.is_loaded()} model={gliner.model_id} entities={len(gliner_ents)}")
                for ent in gliner_ents:
                    line_lbl = str(ent.get("original_label") or "")
                    if _is_label_or_known_noise(ent.get("value", ""), line_label=line_lbl):
                        continue
                    page_num = _resolve_page(int(ent.get("start", 0)), page_spans, default_page=1)
                    val_str = ent["value"]
                    combined.append(
                        {
                            "label": ent["label"],
                            "original_label": ent.get("original_label"),
                            "entity_type": ent.get("entity_type") or str(ent["label"]).lower(),
                            "value": val_str,
                            "original_value": ent.get("original_value") or val_str,
                            "masked_value": _fallback_mask(val_str),
                            "section": "GLiNER NER",
                            "is_personal": True,
                            "is_sensitive": True,
                            "personal_category": ent["personal_category"],
                            "confidence": ent["confidence"],
                            "gliner_confidence": ent["confidence"],
                            "start": ent.get("start", 0),
                            "end": ent.get("end", 0),
                            "page": page_num,
                            "source": "gliner",
                        }
                    )
            except Exception as exc:
                logger.warning(f"GLiNER PII step failed cleanly: {exc}", exc_info=True)

        for pat in _extract_unlabeled_pattern_pii(effective_text):
            line_lbl = str(pat.get("original_label") or "")
            if _is_label_or_known_noise(pat.get("value", ""), line_label=line_lbl):
                continue
            page_num = _resolve_page(int(pat.get("start", 0)), page_spans, default_page=1)
            val_str = pat["value"]
            combined.append(
                {
                    "label": pat["label"],
                    "original_label": pat.get("original_label"),
                    "entity_type": pat.get("entity_type") or str(pat["label"]).lower(),
                    "value": val_str,
                    "original_value": pat.get("original_value") or val_str,
                    "masked_value": _fallback_mask(val_str),
                    "section": "Detected PII",
                    "is_personal": True,
                    "is_sensitive": True,
                    "personal_category": pat["personal_category"],
                    "confidence": pat["confidence"],
                    "start": pat.get("start", 0),
                    "end": pat.get("end", 0),
                    "page": page_num,
                    "source": pat["source"],
                }
            )

        personal = [f for f in combined if f.get("is_personal")]
        non_personal = [f for f in combined if not f.get("is_personal")]

        deduped_personal = deduplicate_entities(personal)
        groups = group_entities_by_person_and_role(deduped_personal)
        enriched_personal = attach_traceable_evidence(
            deduped_personal,
            ocr_result=ocr_result,
            document_id=document_id,
            ocr_provider=ocr_provider,
            ocr_confidence=ocr_confidence,
        )
        # Deduplicate against non_personal fields that share the same normalized value (e.g. Email appearing in both)
        personal_vals = {
            re.sub(r"\s+", " ", str(p.get("value") or "").strip()).lower(): p
            for p in enriched_personal
            if str(p.get("value") or "").strip()
        }
        filtered_non_personal: List[Dict[str, Any]] = []
        for np_f in non_personal:
            nv = re.sub(r"\s+", " ", str(np_f.get("value") or "").strip()).lower()
            if nv and nv in personal_vals:
                # Preserve existing label if more specific, and let the enriched_personal item represent it once
                if np_f.get("label") and personal_vals[nv].get("source") in ("pattern_unlabeled", "gliner"):
                    personal_vals[nv]["label"] = np_f["label"]
                    personal_vals[nv]["original_label"] = np_f.get("original_label") or np_f["label"]
                continue
            filtered_non_personal.append(np_f)
        return {"fields": filtered_non_personal + enriched_personal, "personal_fields": enriched_personal, "entity_groups": groups}


_extractor_singleton: Optional[HybridPIIExtractor] = None


def get_pii_extractor() -> HybridPIIExtractor:
    global _extractor_singleton
    if _extractor_singleton is None:
        _extractor_singleton = HybridPIIExtractor()
    return _extractor_singleton
