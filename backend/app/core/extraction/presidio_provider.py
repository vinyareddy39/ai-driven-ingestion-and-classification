"""Microsoft Presidio PII analyzer with custom Indian & domain recognizers working alongside GLiNER."""

from __future__ import annotations

import logging
import os
import re
import threading
from typing import Any, Dict, List, Optional

from app.core.extraction.gliner_provider import _extract_preceding_line_label, _is_non_pii_or_label

logger = logging.getLogger("core.extraction.presidio")

_PRESIDIO_TO_CATEGORY: Dict[str, str] = {
    "PERSON": "Identity",
    "EMAIL_ADDRESS": "Contact",
    "PHONE_NUMBER": "Contact",
    "IN_PHONE": "Contact",
    "CREDIT_CARD": "Financial",
    "IBAN_CODE": "Financial",
    "IN_IFSC": "Financial",
    "IN_UPI": "Financial",
    "IN_BANK_ACCOUNT": "Financial",
    "IN_PAN": "IDs",
    "IN_AADHAAR": "IDs",
    "IN_VEHICLE": "IDs",
    "IN_DRIVING_LICENSE": "IDs",
    "IN_EMPLOYEE_ID": "IDs",
    "IN_PASSPORT": "IDs",
    "US_SSN": "IDs",
    "US_PASSPORT": "IDs",
    "US_DRIVER_LICENSE": "IDs",
    "IP_ADDRESS": "Digital identifiers",
    "URL": "Digital identifiers",
    "MEDICAL_LICENSE": "Medical",
    "LOCATION": "Address",
}


class PresidioPIIProvider:
    """Lazy-loaded singleton Presidio AnalyzerEngine with custom Indian PII recognizers."""

    _instance: Optional["PresidioPIIProvider"] = None
    _lock = threading.Lock()

    def __init__(self) -> None:
        self._analyzer = None
        self._load_error: Optional[str] = None

    @classmethod
    def get_singleton(cls) -> "PresidioPIIProvider":
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = cls()
        return cls._instance

    def is_loaded(self) -> bool:
        return self._analyzer is not None

    def _ensure_loaded(self) -> bool:
        if self._analyzer is not None:
            return True
        if os.getenv("PRESIDIO_ENABLED", "true").lower() in ("false", "0", "no"):
            return False
        with self._lock:
            if self._analyzer is not None:
                return True
            try:
                from presidio_analyzer import AnalyzerEngine, Pattern, PatternRecognizer
                from presidio_analyzer.nlp_engine import NlpEngineProvider

                nlp_cfg = {
                    "nlp_engine_name": "spacy",
                    "models": [{"lang_code": "en", "model_name": "en_core_web_sm"}],
                }
                nlp_engine = NlpEngineProvider(nlp_configuration=nlp_cfg).create_engine()
                analyzer = AnalyzerEngine(nlp_engine=nlp_engine, supported_languages=["en"])

                custom_recognizers = [
                    PatternRecognizer(
                        supported_entity="IN_PAN",
                        patterns=[Pattern("pan", r"\b[A-Z]{5}[0-9]{4}[A-Z]\b", 0.85)],
                        context=["pan", "permanent account", "tax", "tax identifier"],
                    ),
                    PatternRecognizer(
                        supported_entity="IN_AADHAAR",
                        patterns=[Pattern("aadhaar", r"\b[2-9]\d{3}[\s\-]?\d{4}[\s\-]?\d{4}\b", 0.65)],
                        context=["aadhaar", "uidai", "uid"],
                    ),
                    PatternRecognizer(
                        supported_entity="IN_IFSC",
                        patterns=[Pattern("ifsc", r"\b[A-Z]{4}0[A-Z0-9]{6}\b", 0.85)],
                        context=["ifsc", "bank", "branch"],
                    ),
                    PatternRecognizer(
                        supported_entity="IN_UPI",
                        patterns=[
                            Pattern(
                                "upi",
                                r"\b[A-Za-z0-9._\-]{2,}@(?:ok(?:icici|hdfcbank|axis|sbi)|ybl|ibl|axl|paytm|upi(?:\.[a-z]+)?|icici|sbi|hdfcbank)\b",
                                0.90,
                            )
                        ],
                        context=["upi", "vpa", "payment", "virtual payment"],
                    ),
                    PatternRecognizer(
                        supported_entity="IN_VEHICLE",
                        patterns=[Pattern("vehicle", r"\b[A-Z]{2}[\s\-]?\d{1,2}[\s\-]?[A-Z]{1,3}[\s\-]?\d{3,4}\b", 0.55)],
                        context=["vehicle", "registration", "reg", "plate", "parking"],
                    ),
                    PatternRecognizer(
                        supported_entity="IN_DRIVING_LICENSE",
                        patterns=[Pattern("dl", r"\b(?:DL|MH|KA|TS|AP|TN|KL|GJ|RJ|UP|WB|HR|PB)[\-\s]?\d{2}[\-\s]?\d{4,11}\b", 0.70)],
                        context=["dl", "license", "licence", "id ref", "driving"],
                    ),
                    PatternRecognizer(
                        supported_entity="IN_PHONE",
                        patterns=[Pattern("in_phone", r"(?:\+91[\s\-]?)?\b[6-9]\d{4}[\s\-]?\d{5}\b", 0.65)],
                        context=["phone", "mobile", "contact", "call", "direct phone"],
                    ),
                    PatternRecognizer(
                        supported_entity="IN_BANK_ACCOUNT",
                        patterns=[Pattern("bank_acct", r"\b\d{9,18}\b", 0.35)],
                        context=["account", "bank account", "a/c", "acct", "payment account", "ifsc"],
                    ),
                    PatternRecognizer(
                        supported_entity="IN_EMPLOYEE_ID",
                        patterns=[Pattern("emp_id", r"\b(?:EMP|STAFF|WY|CTR|CARD|CUST|BADGE)[\-_]?[A-Z0-9\-]{2,14}\b", 0.55)],
                        context=["employee", "badge", "staff", "contractor", "customer", "payment reference", "id", "code"],
                    ),
                    PatternRecognizer(
                        supported_entity="IN_PASSPORT",
                        patterns=[Pattern("in_passport", r"\b[A-Z]\d{7}\b", 0.45)],
                        context=["passport", "travel", "visa", "nationality"],
                    ),
                ]
                for rec in custom_recognizers:
                    analyzer.registry.add_recognizer(rec)

                self._analyzer = analyzer
                logger.info("Presidio AnalyzerEngine loaded with custom Indian PII recognizers")
                return True
            except Exception as exc:
                self._load_error = str(exc)
                logger.debug(f"Presidio unavailable (clean skip): {exc}")
                return False

    def analyze(self, text: str, score_threshold: float = 0.45) -> List[Dict[str, Any]]:
        if not (text or "").strip() or not self._ensure_loaded():
            return []

        target_entities = list(_PRESIDIO_TO_CATEGORY.keys())
        results: List[Dict[str, Any]] = []
        seen = set()
        try:
            # Process in chunks to keep spaCy memory bounded on large documents
            chunk_size = 8000
            overlap = 200
            idx = 0
            while idx < len(text):
                chunk = text[idx : idx + chunk_size]
                preds = self._analyzer.analyze(
                    text=chunk,
                    entities=target_entities,
                    language="en",
                    score_threshold=score_threshold,
                )
                for res in preds or []:
                    g_start = idx + int(res.start)
                    g_end = idx + int(res.end)
                    val = text[g_start:g_end].strip()
                    etype = str(res.entity_type or "").strip()
                    if not val or not etype:
                        continue
                    line_lbl = _extract_preceding_line_label(text, g_start)
                    if _is_non_pii_or_label(val, text, line_label=line_lbl):
                        continue
                    # Skip generic LOCATION spans unless preceded by an address-like label
                    if etype == "LOCATION" and not any(k in line_lbl.lower() for k in ("address", "location", "clinic", "residence", "workplace")):
                        continue
                    # Reject noisy spaCy PERSON spans containing digits or spanning newlines (e.g. 'Mahesh Kulkarni\nRelationship')
                    if etype == "PERSON" and ("\n" in val or any(c.isdigit() for c in val)):
                        continue
                    # Reject URL fragments that are actually prefixes/substrings of email or UPI addresses (e.g. 'kavya.na')
                    if etype == "URL":
                        ctx_line = text[max(0, text.rfind("\n", 0, g_start) + 1) : text.find("\n", g_end) if text.find("\n", g_end) != -1 else len(text)]
                        if "@" in ctx_line and any(val.lower() in tok.lower() and "@" in tok for tok in ctx_line.split()):
                            continue
                        if not val.lower().startswith(("http://", "https://", "www.")):
                            continue
                    key = (etype, val.lower(), g_start // 20)
                    if key in seen:
                        continue
                    seen.add(key)
                    cat = _PRESIDIO_TO_CATEGORY.get(etype, "Other personal information")
                    conf = round(float(res.score or 0.5), 4)
                    results.append(
                        {
                            "label": line_lbl or etype.replace("_", " ").title(),
                            "original_label": line_lbl or None,
                            "entity_type": etype.lower(),
                            "value": val,
                            "original_value": val,
                            "personal_category": cat,
                            "confidence": conf,
                            "detection_confidence": conf,
                            "detection_pass": "presidio_analyzer",
                            "start": g_start,
                            "end": g_end,
                            "source": "presidio",
                        }
                    )
                if idx + chunk_size >= len(text):
                    break
                idx += chunk_size - overlap
        except Exception as exc:
            logger.warning(f"Presidio analyze failed cleanly: {exc}")
        return results
