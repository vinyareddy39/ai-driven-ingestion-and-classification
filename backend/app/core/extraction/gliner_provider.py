"""English-focused GLiNER PII NER provider (urchade/gliner_small-v2.1)."""

from __future__ import annotations

from collections import OrderedDict
import hashlib
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from app.core.ocr.huggingface_provider import (
    HuggingFaceProviderBase,
    has_sufficient_disk_space,
    is_hf_offline,
)
from app.core.settings import get_app_settings

logger = logging.getLogger("core.extraction.gliner")

GLINER_LABEL_TO_CATEGORY: Dict[str, str] = {
    "person": "Identity",
    "full name": "Identity",
    "date of birth": "Identity",
    "gender": "Identity",
    "passport number": "IDs",
    "national id": "IDs",
    "social security number": "IDs",
    "aadhaar number": "IDs",
    "pan number": "IDs",
    "driver license": "IDs",
    "employee id": "IDs",
    "student id": "IDs",
    "tax id": "IDs",
    "phone number": "Contact",
    "email": "Contact",
    "address": "Address",
    "street address": "Address",
    "postal code": "Address",
    "bank account": "Financial",
    "iban": "Financial",
    "credit card": "Financial",
    "ifsc code": "Financial",
    "salary": "Financial",
    "medical condition": "Health",
    "medication": "Health",
    "patient id": "Health",
    "insurance policy": "Health",
    "emergency contact": "Relationships",
    "spouse": "Relationships",
    "guardian": "Relationships",
    "username": "Credentials",
    "password": "Credentials",
}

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
_DATE_OR_MONEY_RE = re.compile(
    r"^(?:\d{1,2}[-/][A-Za-z]{3,9}[-/]\d{2,4}|\d{1,2}[-/]\d{1,2}[-/]\d{2,4}|\d{4}[-/]\d{1,2}[-/]\d{1,2}|[$₹€£]\s*[\d,]+(?:\.\d+)?)$",
    re.IGNORECASE,
)


def _is_non_pii_or_label(val: str, full_text: str = "") -> bool:
    """Reject form field labels, dates, currency amounts, and label tokens preceding a colon."""
    cleaned = re.sub(r"\s+", " ", (val or "").strip()).rstrip(":").strip()
    if len(cleaned) < 2:
        return True
    low = cleaned.lower()
    if low in _GENERIC_FIELD_LABELS:
        return True
    if _DATE_OR_MONEY_RE.match(cleaned):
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
        cache_key = hashlib.sha256(text.encode("utf-8", errors="ignore")).hexdigest()
        cached = self._text_cache.get(cache_key)
        if cached is not None:
            return [dict(item) for item in cached]
        if not self._ensure_loaded():
            return []

        target_labels = labels or DEFAULT_PII_LABELS
        chunk_size = 1100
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

            # Deduplicate identical chunks (e.g. repeating boilerplate across large PDFs) before GPU inference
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

            with torch.inference_mode():
                if hasattr(self._model, "inference") and len(unique_texts) > 1:
                    uniq_preds = self._model.inference(unique_texts, target_labels, threshold=threshold, batch_size=16)
                else:
                    uniq_preds = [self._model.predict_entities(ut, target_labels, threshold=threshold) for ut in unique_texts]
            batch_preds = [uniq_preds[uid] for uid in chunk_uidxs]
        except Exception as exc:
            logger.warning(f"GLiNER inference failed cleanly: {exc}")
            return []

        for (offset, _), preds in zip(chunks, batch_preds or []):
            for ent in preds or []:
                val = str(ent.get("text") or "").strip()
                lbl = str(ent.get("label") or "").strip().lower()
                if not val or not lbl or _is_non_pii_or_label(val, text):
                    continue
                g_start = offset + int(ent.get("start", 0))
                g_end = offset + int(ent.get("end", 0))
                span_key = (lbl, val.lower(), g_start // 20)
                if span_key in seen_spans:
                    continue
                seen_spans.add(span_key)
                results.append(
                    {
                        "label": lbl.title(),
                        "value": val,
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

        logger.info(f"GLiNER inference executed: model={self.model_id} chunks={len(chunks)} entities={len(results)}")
        return results
