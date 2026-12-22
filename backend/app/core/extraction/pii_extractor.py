"""Hybrid PII extraction combining GLiNER NER, pattern detection, deduplication, and evidence tracing."""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional

from app.core.interfaces import OCRResult
from app.core.extraction.entity_relationships import deduplicate_entities, group_entities_by_person_and_role
from app.core.extraction.evidence_mapper import attach_traceable_evidence
from app.core.extraction.gliner_provider import GLiNERProvider, _is_non_pii_or_label

logger = logging.getLogger("core.extraction.pii")

_UNLABELED_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
_UNLABELED_PHONE_RE = re.compile(r"(?:\+?\d{1,3}[\s\-]?)?(?:\(?\d{3}\)?[\s\-]?\d{3}[\s\-]?\d{4}|\b\d{5}[\s\-]?\d{5}\b)")
_UNLABELED_AADHAAR_RE = re.compile(r"\b[2-9]\d{3}[\s\-]?\d{4}[\s\-]?\d{4}\b")
_UNLABELED_PAN_RE = re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b")
_UNLABELED_SSN_RE = re.compile(r"\b(?!000|666|9\d{2})\d{3}-\d{2}-\d{4}\b")
_UNLABELED_IFSC_RE = re.compile(r"\b[A-Z]{4}0[A-Z0-9]{6}\b")

_NON_PERSONAL_FIELD_LABELS = re.compile(
    r"^(?:department|dept|joining\s+date|date\s+of\s+joining|issue\s+date|expiry\s+date|date|"
    r"title|heading|section|document\s+type|company|vendor|store|branch|purpose|status|"
    r"amount|total|subtotal|tax|balance|qty|quantity|price|invoice\s*(?:no|number)?|po\s*number)$",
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


def _classify_field_as_personal(label: str, value: str) -> Optional[str]:
    """Return PII category if a key-value field is genuinely personal info, else None."""
    lbl = re.sub(r"\s+", " ", (label or "").strip()).rstrip(":").strip().lower()
    val = (value or "").strip()
    if not lbl or not val or _NON_PERSONAL_FIELD_LABELS.match(lbl):
        return None
    if _is_non_pii_or_label(val):
        return None
    for kw, cat in _PERSONAL_FIELD_LABEL_MAP:
        if kw in lbl:
            return cat
    if _UNLABELED_EMAIL_RE.fullmatch(val):
        return "Contact"
    if _UNLABELED_PAN_RE.fullmatch(val) or _UNLABELED_AADHAAR_RE.fullmatch(val):
        return "IDs"
    if _UNLABELED_IFSC_RE.fullmatch(val):
        return "Financial"
    return None


def _extract_unlabeled_pattern_pii(text: str) -> List[Dict[str, Any]]:
    found: List[Dict[str, Any]] = []
    if not text:
        return found
    for m in _UNLABELED_EMAIL_RE.finditer(text):
        found.append({"label": "Email", "value": m.group(0), "personal_category": "Contact", "confidence": 0.92, "source": "pattern_unlabeled"})
    for m in _UNLABELED_PAN_RE.finditer(text):
        found.append({"label": "PAN Number", "value": m.group(0), "personal_category": "IDs", "confidence": 0.90, "source": "pattern_unlabeled"})
    for m in _UNLABELED_SSN_RE.finditer(text):
        found.append({"label": "SSN", "value": m.group(0), "personal_category": "IDs", "confidence": 0.90, "source": "pattern_unlabeled"})
    for m in _UNLABELED_AADHAAR_RE.finditer(text):
        found.append({"label": "Aadhaar Number", "value": m.group(0), "personal_category": "IDs", "confidence": 0.85, "source": "pattern_unlabeled"})
    for m in _UNLABELED_PHONE_RE.finditer(text):
        digits = re.sub(r"\D", "", m.group(0))
        if 10 <= len(digits) <= 13:
            found.append({"label": "Phone Number", "value": m.group(0).strip(), "personal_category": "Contact", "confidence": 0.82, "source": "pattern_unlabeled"})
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
    ) -> Dict[str, Any]:
        combined: List[Dict[str, Any]] = []
        known_labels = set()
        for f in (existing_fields or []):
            item = dict(f)
            lbl = str(item.get("label") or "").strip().rstrip(":").strip()
            val = str(item.get("value") or "").strip()
            if lbl:
                known_labels.add(lbl.lower())
            if not item.get("is_personal") and lbl and val:
                inferred_cat = _classify_field_as_personal(lbl, val)
                if inferred_cat:
                    item["is_personal"] = True
                    item["personal_category"] = item.get("personal_category") or inferred_cat
            elif item.get("is_personal") and _NON_PERSONAL_FIELD_LABELS.match(lbl):
                item["is_personal"] = False
            combined.append(item)

        def _is_label_or_known_noise(val_str: str) -> bool:
            v_clean = re.sub(r"\s+", " ", (val_str or "").strip()).rstrip(":").strip()
            if not v_clean:
                return True
            if v_clean.lower() in known_labels:
                return True
            return _is_non_pii_or_label(v_clean, full_text)

        try:
            gliner = GLiNERProvider.get_singleton()
            gliner_ents = gliner.predict_entities(full_text)
            logger.info(f"HybridPIIExtractor GLiNER executed={gliner.is_loaded()} model={gliner.model_id} entities={len(gliner_ents)}")
            for ent in gliner_ents:
                if _is_label_or_known_noise(ent.get("value", "")):
                    continue
                combined.append(
                    {
                        "label": ent["label"],
                        "value": ent["value"],
                        "section": "GLiNER NER",
                        "is_personal": True,
                        "personal_category": ent["personal_category"],
                        "confidence": ent["confidence"],
                        "page": 1,
                        "source": "gliner",
                    }
                )
        except Exception as exc:
            logger.warning(f"GLiNER PII step failed cleanly: {exc}", exc_info=True)

        for pat in _extract_unlabeled_pattern_pii(full_text):
            if _is_label_or_known_noise(pat.get("value", "")):
                continue
            combined.append(
                {
                    "label": pat["label"],
                    "value": pat["value"],
                    "section": "Detected PII",
                    "is_personal": True,
                    "personal_category": pat["personal_category"],
                    "confidence": pat["confidence"],
                    "page": 1,
                    "source": pat["source"],
                }
            )

        personal = [f for f in combined if f.get("is_personal")]
        non_personal = [f for f in combined if not f.get("is_personal")]

        deduped_personal = deduplicate_entities(personal)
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
                if np_f.get("label") and personal_vals[nv].get("source") == "pattern_unlabeled":
                    personal_vals[nv]["label"] = np_f["label"]
                continue
            filtered_non_personal.append(np_f)
        groups = group_entities_by_person_and_role(enriched_personal)
        return {"fields": filtered_non_personal + enriched_personal, "personal_fields": enriched_personal, "entity_groups": groups}


_extractor_singleton: Optional[HybridPIIExtractor] = None


def get_pii_extractor() -> HybridPIIExtractor:
    global _extractor_singleton
    if _extractor_singleton is None:
        _extractor_singleton = HybridPIIExtractor()
    return _extractor_singleton
