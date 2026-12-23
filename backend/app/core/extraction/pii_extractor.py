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
_UNLABELED_UPI_RE = re.compile(
    r"\b[A-Za-z0-9._\-]{2,}@(?:ok(?:icici|hdfcbank|axis|sbi)|ybl|ibl|axl|paytm|upi(?:\.[a-z]+)?|icici|sbi|hdfcbank|apl|fbl|jupiteraxis|sliceaxis|kotak|indus|federal|barodampay|cnrb|pnb|unionbank|mahb|boi|indianbank)\b",
    re.IGNORECASE,
)
_UNLABELED_PHONE_RE = re.compile(r"(?:\+?\d{1,3}[\s\-]?)?(?:\(?\d{3}\)?[\s\-]?\d{3}[\s\-]?\d{4}|\b\d{5}[\s\-]?\d{5}\b)")
_UNLABELED_AADHAAR_RE = re.compile(r"\b[2-9]\d{3}[\s\-]?\d{4}[\s\-]?\d{4}\b")
_UNLABELED_PAN_RE = re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b")
_UNLABELED_SSN_RE = re.compile(r"\b(?!000|666|9\d{2})\d{3}-\d{2}-\d{4}\b")
_UNLABELED_IFSC_RE = re.compile(r"\b[A-Z]{4}0[A-Z0-9]{6}\b")
_UNLABELED_IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b")
_UNLABELED_CARD_ENDING_RE = re.compile(
    r"\b(?:card\s+ending(?:\s+in)?|ending\s+in|last\s+4\s+digits(?:\s+of\s+card)?)\s*[:#\-]?\s*(\*{0,4}\s*\d{4})\b",
    re.IGNORECASE,
)
_UNLABELED_VEHICLE_RE = re.compile(
    r"\b(?:vehicle(?:\s+reg(?:istration)?|\s+no\.?|\s+number)?|reg(?:istration)?\s*(?:no\.?|number)|license\s+plate)\s*[:#\-]?\s*([A-Z]{2}[\s\-]?\d{1,2}[\s\-]?[A-Z]{1,3}[\s\-]?\d{3,4})\b",
    re.IGNORECASE,
)

_NON_PERSONAL_FIELD_LABELS = re.compile(
    r"^(?:department|dept|joining\s+date|date\s+of\s+joining|issue\s+date|expiry\s+date|due\s+date|invoice\s+date|date|"
    r"heading|section|document\s+type|company|vendor|store|branch|purpose|status|"
    r"amount|total|subtotal|tax|balance|qty|quantity|price|invoice\s*(?:no|number)?|po\s*number|order\s*number|"
    r"helpdesk|switchboard|bank\s+support|desk\s+extension|extension|ext|emergency\s+services|"
    r"unit|gate|room|sheet|batch|internal\s+ticket|form|prepared)$",
    re.IGNORECASE,
)
_PERSONAL_FIELD_LABEL_MAP = (
    ("upi", "Financial"),
    ("vpa", "Financial"),
    ("card ending", "Financial"),
    ("emergency contact phone", "Contact"),
    ("emergency contact name", "Identity"),
    ("emergency contact", "Identity"),
    ("relationship to", "Relationships"),
    ("employee name", "Identity"),
    ("full name", "Identity"),
    ("doctor", "Identity"),
    ("physician", "Identity"),
    ("technician", "Identity"),
    ("recipient name", "Identity"),
    ("customer name", "Identity"),
    ("visitor name", "Identity"),
    ("also known as", "Identity"),
    ("alias", "Identity"),
    ("name", "Identity"),
    ("professional role", "Employment"),
    ("designation", "Employment"),
    ("job title", "Employment"),
    ("occupation", "Employment"),
    ("contractor code", "IDs"),
    ("tax identifier", "IDs"),
    ("customer ref", "IDs"),
    ("recipient ref", "IDs"),
    ("visitor id", "IDs"),
    ("vehicle", "IDs"),
    ("license plate", "IDs"),
    ("employee id", "IDs"),
    ("aadhaar", "IDs"),
    ("pan", "IDs"),
    ("passport", "IDs"),
    ("voter", "IDs"),
    ("ifsc", "Financial"),
    ("bank account", "Financial"),
    ("account", "Financial"),
    ("work email", "Contact"),
    ("direct phone", "Contact"),
    ("email", "Contact"),
    ("phone", "Contact"),
    ("mobile", "Contact"),
    ("clinic location", "Address"),
    ("workplace", "Address"),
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


_GENERIC_COL_LABEL_RE = re.compile(
    r"^(?:col(?:umn)?\s*\d+|unnamed:\s*\d+|synthetic\s+test\s+data|field\s*\d+)$",
    re.IGNORECASE,
)


def _prefer_semantic_label(raw_label: str, semantic_label: str) -> str:
    """Never use generic spreadsheet placeholder names (Col3, Column 4) when a semantic label exists."""
    clean = (raw_label or "").strip()
    if not clean or _GENERIC_COL_LABEL_RE.match(clean):
        return semantic_label
    return clean


def _extract_unlabeled_pattern_pii(text: str) -> List[Dict[str, Any]]:
    found: List[Dict[str, Any]] = []
    if not text:
        return found

    def _add_match(m: re.Match, default_label: str, entity_type: str, cat: str, conf: float, val_override: Optional[str] = None) -> None:
        val = (val_override or m.group(0)).strip()
        line_lbl = _extract_preceding_line_label(text, m.start())
        eff_label = _prefer_semantic_label(line_lbl, default_label)
        found.append({
            "label": eff_label,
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

    for m in _UNLABELED_UPI_RE.finditer(text):
        _add_match(m, "UPI ID", "upi id", "Financial", 0.92)
    for m in _UNLABELED_EMAIL_RE.finditer(text):
        if _UNLABELED_UPI_RE.fullmatch(m.group(0)):
            continue
        line_lbl = _extract_preceding_line_label(text, m.start())
        if any(k in line_lbl.lower() for k in ("upi", "vpa", "virtual payment")):
            _add_match(m, "UPI ID", "upi id", "Financial", 0.92)
        else:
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
    for m in _UNLABELED_CARD_ENDING_RE.finditer(text):
        _add_match(m, "Card Ending", "card ending digits", "Financial", 0.88, val_override=m.group(0).strip())
    for m in _UNLABELED_VEHICLE_RE.finditer(text):
        _add_match(m, "Vehicle Registration", "vehicle registration", "IDs", 0.88, val_override=m.group(1).strip())
    for m in _UNLABELED_PHONE_RE.finditer(text):
        digits = re.sub(r"\D", "", m.group(0))
        if 10 <= len(digits) <= 13:
            _add_match(m, "Phone Number", "phone number", "Contact", 0.82)
    return found


_ALIAS_CUE_RE = re.compile(
    r"\b(?:a\.?k\.?a\.?|also\s+known\s+as|formerly\s+known\s+as|formerly|alias|fka|n[eé]e)[ \t]*[:\-]?[ \t]*"
    r"([A-Z][A-Za-z.'\-]+(?:[ \t]+[A-Z][A-Za-z.'\-]+){0,3})",
    re.IGNORECASE,
)
_RELATIONSHIP_CUE_RE = re.compile(
    r"\b(?:c/o|s/o|d/o|w/o|care\s+of|son\s+of|daughter\s+of|wife\s+of|husband\s+of|"
    r"guardian|next\s+of\s+kin|emergency\s+contact|beneficiary)[ \t]*[:\-]?[ \t]*"
    r"([A-Z][A-Za-z.'\-]+(?:[ \t]+[A-Z][A-Za-z.'\-]+){0,3})",
    re.IGNORECASE,
)
_SIGNATURE_CUE_RE = re.compile(
    r"\b(?:signed\s+by|authorized\s+signatory|signature\s+of|signatory)[ \t]*[:\-]?[ \t]*"
    r"([A-Z][A-Za-z.'\-]+(?:[ \t]+[A-Z][A-Za-z.'\-]+){0,3})",
    re.IGNORECASE,
)
_NON_PII_CONTEXT_RE = re.compile(
    r"\b(?:invoice\s*(?:no|number|date|total)|po\s*number|subtotal|grand\s+total|tax\s+amount|unit\s+price)\b",
    re.IGNORECASE,
)


def _extract_contextual_pii(text: str) -> List[Dict[str, Any]]:
    """Pass 3: Extract relationship, alias, and signature spans from unstructured paragraphs/footnotes."""
    found: List[Dict[str, Any]] = []
    if not text:
        return found

    def _add_ctx(m: re.Match, label: str, entity_type: str, cat: str, conf: float) -> None:
        val = re.sub(r"\s+", " ", (m.group(1) or "").strip()).rstrip(".,;:")
        if len(val) < 2 or _is_non_pii_or_label(val, text):
            return
        found.append({
            "label": label,
            "original_label": label,
            "entity_type": entity_type,
            "value": val,
            "original_value": val,
            "personal_category": cat,
            "confidence": conf,
            "detection_confidence": conf,
            "detection_pass": "pass3_contextual",
            "start": m.start(1),
            "end": m.end(1),
            "source": "contextual_cue",
        })

    for m in _ALIAS_CUE_RE.finditer(text):
        _add_ctx(m, "Alias / Former Name", "former name or alias", "Identity", 0.86)
    for m in _RELATIONSHIP_CUE_RE.finditer(text):
        _add_ctx(m, "Related Contact", "family member or emergency contact", "Relationships", 0.85)
    for m in _SIGNATURE_CUE_RE.finditer(text):
        _add_ctx(m, "Signatory", "signature", "Identity", 0.84)
    return found


def _evaluate_contextual_pii(candidate: Dict[str, Any], full_text: str) -> Tuple[bool, float, bool, Optional[str]]:
    """Independently evaluate whether a candidate is genuinely PII.

    Returns (keep, classification_confidence, needs_review, check_reason).
    Ambiguous/low-confidence candidates are kept and flagged for human review instead of silently dropped.
    """
    val = str(candidate.get("value") or "").strip()
    lbl = str(candidate.get("original_label") or candidate.get("label") or "").strip()
    cat = str(candidate.get("personal_category") or "Identity")
    det_conf = float(candidate.get("detection_confidence") or candidate.get("confidence") or 0.5)
    start = int(candidate.get("start") or 0)
    end = int(candidate.get("end") or 0)

    if not val:
        return False, 0.0, False, None

    # Surrounding context window (±100 chars)
    ctx_lo = max(0, start - 100)
    ctx_hi = min(len(full_text), end + 100) if full_text else 0
    ctx = full_text[ctx_lo:ctx_hi] if full_text and end > start else ""

    # Reject pure numeric tokens on invoice/subtotal/PO lines unless explicitly personal
    if re.fullmatch(r"[\d,.\-]+", val) and _NON_PII_CONTEXT_RE.search(ctx) and cat not in ("Contact", "IDs"):
        return False, 0.15, False, None

    has_explicit_personal_lbl = bool(lbl and any(kw in lbl.lower() for kw, _ in _PERSONAL_FIELD_LABEL_MAP))
    has_strong_format = bool(
        _UNLABELED_EMAIL_RE.fullmatch(val)
        or _UNLABELED_PAN_RE.fullmatch(val)
        or _UNLABELED_SSN_RE.fullmatch(val)
        or _UNLABELED_IFSC_RE.fullmatch(val)
        or _UNLABELED_IBAN_RE.fullmatch(val)
        or _UNLABELED_AADHAAR_RE.fullmatch(val)
    )

    if has_strong_format or has_explicit_personal_lbl or candidate.get("source") == "contextual_cue":
        cls_conf = round(max(det_conf, 0.86), 4)
        return True, cls_conf, False, None

    if det_conf >= 0.48:
        cls_conf = round(min(0.95, det_conf + 0.08), 4)
        return True, cls_conf, False, None

    # Borderline/ambiguous context (0.32..0.479): keep and flag for human review rather than silently dropping
    cls_conf = round(max(0.40, det_conf), 4)
    return True, cls_conf, True, "Ambiguous context or low GLiNER confidence — verify if personal information"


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
                if _GENERIC_COL_LABEL_RE.match(lbl):
                    # Upgrade generic spreadsheet headers (e.g. Col3, Synthetic test data) to semantic category/label
                    if _UNLABELED_UPI_RE.fullmatch(val):
                        item["personal_category"] = "Financial"
                        item["label"] = "UPI ID"
                    elif _UNLABELED_EMAIL_RE.fullmatch(val):
                        item["personal_category"] = "Contact"
                        item["label"] = "Email"
                    elif item.get("personal_category") in (None, "Digital identifiers"):
                        item["personal_category"] = "Identity"
                        item["label"] = "Person Name"
                item.setdefault("detection_confidence", float(item.get("confidence") or 0.90))
                item.setdefault("classification_confidence", float(item.get("confidence") or 0.90))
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

        # Pass 1 & Pass 2: Multi-pass GLiNER NER
        if gliner is not None and effective_text.strip():
            try:
                gliner_ents = gliner.predict_entities(effective_text)
                logger.info(f"HybridPIIExtractor GLiNER executed={gliner.is_loaded()} model={gliner.model_id} entities={len(gliner_ents)}")
                for ent in gliner_ents:
                    line_lbl = str(ent.get("original_label") or "")
                    if _is_label_or_known_noise(ent.get("value", ""), line_label=line_lbl):
                        continue
                    keep, cls_conf, needs_rev, rev_reason = _evaluate_contextual_pii(ent, effective_text)
                    if not keep:
                        continue
                    page_num = _resolve_page(int(ent.get("start", 0)), page_spans, default_page=1)
                    val_str = ent["value"]
                    det_conf = float(ent.get("detection_confidence") or ent.get("confidence") or 0.5)
                    combined.append(
                        {
                            "label": _prefer_semantic_label(ent["label"], str(ent.get("entity_type") or ent["label"]).title()),
                            "original_label": ent.get("original_label"),
                            "entity_type": ent.get("entity_type") or str(ent["label"]).lower(),
                            "value": val_str,
                            "original_value": ent.get("original_value") or val_str,
                            "masked_value": _fallback_mask(val_str),
                            "section": "GLiNER NER",
                            "is_personal": True,
                            "is_sensitive": True,
                            "personal_category": ent["personal_category"],
                            "confidence": det_conf,
                            "detection_confidence": det_conf,
                            "classification_confidence": cls_conf,
                            "gliner_confidence": det_conf,
                            "detection_pass": ent.get("detection_pass", "pass2_specific"),
                            "review": needs_rev,
                            "check_reason": rev_reason,
                            "start": ent.get("start", 0),
                            "end": ent.get("end", 0),
                            "page": page_num,
                            "source": "gliner",
                        }
                    )
            except Exception as exc:
                logger.warning(f"GLiNER PII step failed cleanly: {exc}", exc_info=True)

        # Pass 3: Contextual relationship, alias, and signature spans + complementary regex validators
        for ctx_ent in _extract_contextual_pii(effective_text):
            line_lbl = str(ctx_ent.get("original_label") or "")
            if _is_label_or_known_noise(ctx_ent.get("value", ""), line_label=line_lbl):
                continue
            page_num = _resolve_page(int(ctx_ent.get("start", 0)), page_spans, default_page=1)
            val_str = ctx_ent["value"]
            combined.append(
                {
                    "label": ctx_ent["label"],
                    "original_label": ctx_ent.get("original_label"),
                    "entity_type": ctx_ent.get("entity_type"),
                    "value": val_str,
                    "original_value": ctx_ent.get("original_value") or val_str,
                    "masked_value": _fallback_mask(val_str),
                    "section": "Contextual PII",
                    "is_personal": True,
                    "is_sensitive": True,
                    "personal_category": ctx_ent["personal_category"],
                    "confidence": ctx_ent["confidence"],
                    "detection_confidence": ctx_ent["detection_confidence"],
                    "classification_confidence": ctx_ent["confidence"],
                    "detection_pass": "pass3_contextual",
                    "start": ctx_ent.get("start", 0),
                    "end": ctx_ent.get("end", 0),
                    "page": page_num,
                    "source": ctx_ent["source"],
                }
            )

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
                    "detection_confidence": pat["confidence"],
                    "classification_confidence": pat["confidence"],
                    "detection_pass": "pass3_regex",
                    "start": pat.get("start", 0),
                    "end": pat.get("end", 0),
                    "page": page_num,
                    "source": pat["source"],
                }
            )

        # Pass 3b: Microsoft Presidio (multi-recognizer + custom Indian rules) + Optional Azure Language PII & Gemini
        try:
            from app.core.extraction.presidio_provider import PresidioPIIProvider

            for pr_ent in PresidioPIIProvider.get_singleton().analyze(effective_text):
                line_lbl = str(pr_ent.get("original_label") or "")
                if _is_label_or_known_noise(pr_ent.get("value", ""), line_label=line_lbl):
                    continue
                keep, cls_conf, needs_rev, rev_reason = _evaluate_contextual_pii(pr_ent, effective_text)
                if not keep:
                    continue
                page_num = _resolve_page(int(pr_ent.get("start", 0)), page_spans, default_page=1)
                val_str = pr_ent["value"]
                combined.append(
                    {
                        **pr_ent,
                        "label": _prefer_semantic_label(pr_ent["label"], str(pr_ent.get("entity_type") or pr_ent["label"]).replace("_", " ").title()),
                        "masked_value": _fallback_mask(val_str),
                        "section": "Presidio PII",
                        "is_personal": True,
                        "is_sensitive": True,
                        "classification_confidence": cls_conf,
                        "review": needs_rev,
                        "check_reason": rev_reason,
                        "page": page_num,
                    }
                )
        except Exception as _pr_exc:
            logger.debug(f"Presidio PII pass skipped: {_pr_exc}")

        try:
            from app.core.extraction.azure_ai_provider import (
                AzureLanguagePIIProvider,
                gemini_enrich_pii_and_relationships,
            )

            for az_ent in AzureLanguagePIIProvider.detect_pii(effective_text):
                az_line_lbl = _extract_preceding_line_label(effective_text, int(az_ent.get("start", 0)))
                if _is_label_or_known_noise(az_ent.get("value", ""), line_label=az_line_lbl):
                    continue
                page_num = _resolve_page(int(az_ent.get("start", 0)), page_spans, default_page=1)
                val_str = az_ent["value"]
                combined.append(
                    {
                        **az_ent,
                        "masked_value": _fallback_mask(val_str),
                        "section": "Azure Language PII",
                        "is_personal": True,
                        "is_sensitive": True,
                        "classification_confidence": az_ent.get("confidence", 0.85),
                        "page": page_num,
                    }
                )

            for gm_ent in gemini_enrich_pii_and_relationships(effective_text):
                if _is_label_or_known_noise(gm_ent.get("value", ""), line_label=str(gm_ent.get("original_label") or "")):
                    continue
                page_num = _resolve_page(int(gm_ent.get("start", 0)), page_spans, default_page=1)
                val_str = gm_ent["value"]
                combined.append(
                    {
                        **gm_ent,
                        "masked_value": _fallback_mask(val_str),
                        "section": "Gemini Structured PII",
                        "is_personal": True,
                        "is_sensitive": True,
                        "page": page_num,
                    }
                )
        except Exception as _ai_exc:
            logger.debug(f"Optional Azure/Gemini PII pass skipped: {_ai_exc}")

        personal = [f for f in combined if f.get("is_personal")]
        non_personal = [f for f in combined if not f.get("is_personal")]

        deduped_personal = deduplicate_entities(personal)
        # Preserve cross-references like "same as above" and resolve when unambiguous
        _last_by_cat: Dict[str, str] = {}
        for p_it in deduped_personal:
            pv = str(p_it.get("value") or "").strip()
            pc = str(p_it.get("personal_category") or "")
            if re.match(r"^(?:same\s+as\s+(?:above|applicant|record\s*[a-z0-9]*)|as\s+above)$", pv, re.IGNORECASE):
                p_it["original_value"] = pv
                if pc in _last_by_cat:
                    p_it["resolved_value"] = _last_by_cat[pc]
                else:
                    p_it["review"] = True
                    p_it["check_reason"] = "Cross-reference value requires manual verification"
            elif pv and pc:
                _last_by_cat[pc] = pv
        groups = group_entities_by_person_and_role(deduped_personal, full_text=effective_text)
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
