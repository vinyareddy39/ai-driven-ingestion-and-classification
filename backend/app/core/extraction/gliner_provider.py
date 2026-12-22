"""English-focused universal GLiNER PII NER provider (urchade/gliner_small-v2.1)."""

from __future__ import annotations

from collections import OrderedDict
import hashlib
import logging
import os
import re
from typing import Any, Dict, List, Optional, Tuple

from app.core.ocr.huggingface_provider import (
    HuggingFaceProviderBase,
    has_sufficient_disk_space,
    is_hf_offline,
)
from app.core.settings import get_app_settings

logger = logging.getLogger("core.extraction.gliner")

# Focused semantic label groups so each GLiNER pass fits cleanly inside DeBERTa's token window.
GLINER_ENTITY_GROUPS: Tuple[Dict[str, str], ...] = (
    {
        "person name": "Identity",
        "full name": "Identity",
        "date of birth": "Identity",
        "age": "Identity",
        "gender": "Identity",
        "nationality": "Identity",
        "occupation or job title": "Identity",
        "marital status": "Identity",
        "emergency contact": "Relationships",
        "spouse or partner": "Relationships",
        "parent or guardian": "Relationships",
        "next of kin": "Relationships",
        "beneficiary": "Relationships",
        "medical condition or diagnosis": "Health",
        "medication": "Health",
        "blood group": "Health",
    },
    {
        "phone number": "Contact",
        "email address": "Contact",
        "fax number": "Contact",
        "home or street address": "Address",
        "residential address": "Address",
        "postal or zip code": "Address",
        "place of birth": "Address",
        "website or social profile": "Contact",
        "username": "Credentials",
        "password": "Credentials",
        "ip address": "Credentials",
        "vehicle registration": "IDs",
        "signature": "Identity",
    },
    {
        "passport number": "IDs",
        "national id number": "IDs",
        "social security number": "IDs",
        "aadhaar number": "IDs",
        "pan card number": "IDs",
        "driver license number": "IDs",
        "voter id": "IDs",
        "taxpayer id": "IDs",
        "employee id": "IDs",
        "student id": "IDs",
        "patient or medical record id": "Health",
        "professional license number": "IDs",
        "bank account number": "Financial",
        "iban": "Financial",
        "ifsc or swift code": "Financial",
        "credit or debit card number": "Financial",
        "upi id": "Financial",
        "salary or compensation": "Financial",
        "insurance policy number": "Health",
    },
)

GLINER_LABEL_TO_CATEGORY: Dict[str, str] = {
    lbl: cat
    for grp in GLINER_ENTITY_GROUPS
    for lbl, cat in grp.items()
}
# Backwards-compatible aliases
GLINER_LABEL_TO_CATEGORY.update({
    "person": "Identity",
    "email": "Contact",
    "address": "Address",
    "street address": "Address",
    "postal code": "Address",
    "national id": "IDs",
    "pan number": "IDs",
    "driver license": "IDs",
    "tax id": "IDs",
    "bank account": "Financial",
    "credit card": "Financial",
    "ifsc code": "Financial",
    "salary": "Financial",
    "medical condition": "Health",
    "patient id": "Health",
    "insurance policy": "Health",
    "spouse": "Relationships",
    "guardian": "Relationships",
})


def register_pii_labels(labels_map: Dict[str, str]) -> None:
    """Register additional custom PII entity descriptions at runtime."""
    for lbl, cat in (labels_map or {}).items():
        clean = re.sub(r"\s+", " ", str(lbl or "").strip().lower())
        if clean:
            GLINER_LABEL_TO_CATEGORY[clean] = str(cat or "Identity").strip() or "Identity"


def _load_extra_labels_from_env() -> List[str]:
    raw = os.getenv("GLINER_EXTRA_LABELS", "").strip()
    extras: List[str] = []
    if not raw:
        return extras
    for item in raw.split(","):
        part = item.strip()
        if not part:
            continue
        if ":" in part:
            lbl, cat = part.split(":", 1)
            lbl_c = lbl.strip().lower()
            if lbl_c:
                GLINER_LABEL_TO_CATEGORY[lbl_c] = cat.strip() or "Identity"
                extras.append(lbl_c)
        else:
            lbl_c = part.lower()
            GLINER_LABEL_TO_CATEGORY.setdefault(lbl_c, "Identity")
            extras.append(lbl_c)
    return extras


DEFAULT_PII_LABELS = list(GLINER_LABEL_TO_CATEGORY.keys())

_GENERIC_FIELD_LABELS = {
    "name", "full name", "employee name", "customer name", "patient name", "applicant name",
    "employee id", "emp id", "staff id", "student id", "patient id", "user id", "id",
    "department", "dept", "designation", "role", "title", "heading", "document type",
    "joining date", "date of joining", "date", "dob", "date of birth", "issue date", "expiry date",
    "email", "email address", "e-mail", "phone", "phone number", "mobile", "mobile number", "contact",
    "address", "present address", "residential address", "permanent address",
    "emergency contact", "emergency contact name", "emergency contact phone",
    "pan", "pan number", "aadhaar", "aadhaar number", "ifsc", "ifsc code",
    "bank account", "account number", "salary", "amount", "total", "signature",
}
_NON_PERSONAL_LINE_LABELS = {
    "department", "dept", "joining date", "date of joining", "issue date", "expiry date",
    "invoice date", "due date", "date", "title", "heading", "section", "document type",
    "company", "vendor", "store", "branch", "purpose", "status", "amount", "total",
    "subtotal", "tax", "balance", "qty", "quantity", "price", "invoice no", "invoice number",
    "po number", "order number",
}
_PERSONAL_DATE_LABELS = ("birth", "dob", "born")
_PERSONAL_MONEY_LABELS = ("salary", "compensation", "ctc", "income", "wage", "pension", "stipend")
_DATE_OR_MONEY_RE = re.compile(
    r"^(?:\d{1,2}[-/][A-Za-z]{3,9}[-/]\d{2,4}|\d{1,2}[-/]\d{1,2}[-/]\d{2,4}|\d{4}[-/]\d{1,2}[-/]\d{1,2}|[$₹€£]\s*[\d,]+(?:\.\d+)?)$",
    re.IGNORECASE,
)


def _extract_preceding_line_label(full_text: str, start: int) -> str:
    """Return the field label preceding `start` on the same line (e.g. 'Label: Value'), if any."""
    if not full_text or start <= 0:
        return ""
    line_start = full_text.rfind("\n", 0, start) + 1
    prefix = full_text[line_start:start]
    if ":" not in prefix:
        return ""
    raw_lbl = prefix.split(":", 1)[0].strip()
    raw_lbl = re.sub(r"^[\s•\-\*\d\.]+", "", raw_lbl).strip()
    if 1 <= len(raw_lbl.split()) <= 6 and len(raw_lbl) <= 60:
        return raw_lbl
    return ""


def _is_non_pii_or_label(val: str, full_text: str = "", line_label: str = "") -> bool:
    """Reject form field labels, non-personal dates/currency amounts, and label tokens preceding a colon."""
    cleaned = re.sub(r"\s+", " ", (val or "").strip()).rstrip(":").strip()
    if len(cleaned) < 2:
        return True
    low = cleaned.lower()
    if low in _GENERIC_FIELD_LABELS:
        return True
    lbl_low = re.sub(r"\s+", " ", (line_label or "").strip()).rstrip(":").strip().lower()
    if lbl_low and lbl_low in _NON_PERSONAL_LINE_LABELS:
        return True
    if _DATE_OR_MONEY_RE.match(cleaned):
        # Dates/money are PII only when their surrounding field label marks them as personal (e.g. DOB, Salary).
        if lbl_low and (
            any(k in lbl_low for k in _PERSONAL_DATE_LABELS)
            or any(k in lbl_low for k in _PERSONAL_MONEY_LABELS)
        ):
            return False
        return True
    if full_text and re.search(rf"(?im)(?:^|\n)\s*{re.escape(cleaned)}\s*:", full_text):
        return True
    return False


class GLiNERProvider(HuggingFaceProviderBase):
    """Lazy-loaded GLiNER provider for English PII detection including unlabeled spans."""

    DEFAULT_MODEL = "urchade/gliner_small-v2.1"

    def __init__(self, model_id: Optional[str] = None, **kwargs: Any):
        resolved = model_id or get_app_settings().HF_GLINER_MODEL or self.DEFAULT_MODEL
        super().__init__(model_id=resolved, **kwargs)
        self._text_cache: "OrderedDict[str, List[Dict[str, Any]]]" = OrderedDict()

    def _ensure_loaded(self) -> bool:
        if self._model is not None:
            return True
        with self._load_lock:
            if self._model is not None:
                return True
            try:
                from gliner import GLiNER

                cache_dir = self.cache_dir
                logger.info(f"Loading GLiNER model={self.model_id} device={self.device} cache_dir={cache_dir}")
                loaded = False
                for cdir in (cache_dir, None):
                    try:
                        kw: Dict[str, Any] = {"local_files_only": True}
                        if cdir:
                            kw["cache_dir"] = cdir
                        if self.hf_token:
                            kw["token"] = self.hf_token
                        self._model = GLiNER.from_pretrained(self.model_id, **kw)
                        loaded = True
                        break
                    except Exception:
                        continue

                if not loaded:
                    if is_hf_offline() or not has_sufficient_disk_space(cache_dir, min_gb=1.0):
                        raise RuntimeError(f"GLiNER weights for {self.model_id} unavailable offline or low disk.")
                    net_kw: Dict[str, Any] = {"cache_dir": cache_dir}
                    if self.hf_token:
                        net_kw["token"] = self.hf_token
                    self._model = GLiNER.from_pretrained(self.model_id, **net_kw)

                if hasattr(self._model, "to") and self.device == "cuda":
                    self._model = self._model.to("cuda")
                logger.info(f"GLiNER loaded successfully: model={self.model_id} device={self.device}")
                return True
            except Exception as exc:
                self._load_error = str(exc)
                logger.warning(f"GLiNER load failed for model={self.model_id}: {exc}")
                return False

    def predict_entities(
        self,
        text: str,
        labels: Optional[List[str]] = None,
        threshold: float = 0.42,
    ) -> List[Dict[str, Any]]:
        settings = get_app_settings()
        if not settings.HF_GLINER_ENABLED or not (text or "").strip():
            return []

        extra_labels = _load_extra_labels_from_env()
        if labels:
            label_batches = [labels[i : i + 18] for i in range(0, len(labels), 18)]
        else:
            label_batches = [list(grp.keys()) for grp in GLINER_ENTITY_GROUPS]
            if extra_labels:
                label_batches.append(extra_labels[:18])

        labels_sig = "|".join(",".join(b) for b in label_batches)
        cache_key = hashlib.sha256(f"{labels_sig}\n{text}".encode("utf-8", errors="ignore")).hexdigest()
        cached = self._text_cache.get(cache_key)
        if cached is not None:
            return [dict(item) for item in cached]
        if not self._ensure_loaded():
            return []

        chunk_size = 900
        overlap = 150
        chunks: List[Tuple[int, str]] = []
        idx = 0
        text_len = len(text)
        while idx < text_len:
            chunks.append((idx, text[idx : idx + chunk_size]))
            if idx + chunk_size >= text_len:
                break
            idx += max(1, chunk_size - overlap)

        results: List[Dict[str, Any]] = []
        seen_spans = set()

        try:
            import torch

            # Deduplicate identical chunks (e.g. repeating boilerplate across large PDFs) before inference
            unique_texts: List[str] = []
            text_to_uidx: Dict[str, int] = {}
            chunk_uidxs: List[int] = []
            for _, ctxt in chunks:
                uid = text_to_uidx.get(ctxt)
                if uid is None:
                    uid = len(unique_texts)
                    text_to_uidx[ctxt] = uid
                    unique_texts.append(ctxt)
                chunk_uidxs.append(uid)

            merged_chunk_preds: List[List[Dict[str, Any]]] = [[] for _ in chunks]
            with torch.inference_mode():
                for batch_labels in label_batches:
                    if hasattr(self._model, "inference") and len(unique_texts) > 1:
                        uniq_preds = self._model.inference(unique_texts, batch_labels, threshold=threshold, batch_size=16)
                    else:
                        uniq_preds = [self._model.predict_entities(ut, batch_labels, threshold=threshold) for ut in unique_texts]
                    for c_i, uid in enumerate(chunk_uidxs):
                        merged_chunk_preds[c_i].extend(uniq_preds[uid] or [])
        except Exception as exc:
            logger.warning(f"GLiNER inference failed cleanly: {exc}")
            return []

        for (offset, _), preds in zip(chunks, merged_chunk_preds):
            for ent in preds:
                val = str(ent.get("text") or "").strip()
                lbl = str(ent.get("label") or "").strip().lower()
                if not val or not lbl:
                    continue
                g_start = offset + int(ent.get("start", 0))
                g_end = offset + int(ent.get("end", 0))
                line_label = _extract_preceding_line_label(text, g_start)
                if _is_non_pii_or_label(val, text, line_label=line_label):
                    continue
                span_key = (lbl, val.lower(), g_start // 20)
                if span_key in seen_spans:
                    continue
                seen_spans.add(span_key)
                results.append(
                    {
                        "label": line_label or lbl.title(),
                        "original_label": line_label or None,
                        "entity_type": lbl,
                        "value": val,
                        "original_value": val,
                        "personal_category": GLINER_LABEL_TO_CATEGORY.get(lbl, "Identity"),
                        "confidence": round(float(ent.get("score", 0.5)), 4),
                        "start": g_start,
                        "end": g_end,
                        "source": "gliner",
                    }
                )

        self._text_cache[cache_key] = [dict(r) for r in results]
        if len(self._text_cache) > 512:
            self._text_cache.popitem(last=False)

        logger.info(f"GLiNER inference executed: model={self.model_id} chunks={len(chunks)} batches={len(label_batches)} entities={len(results)}")
        return results
