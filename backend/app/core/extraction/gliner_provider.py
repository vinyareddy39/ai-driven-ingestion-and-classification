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

# Pass 1: Broad high-recall PII descriptions (lower threshold, followed by contextual filtering)
GLINER_PASS1_BROAD_LABELS: Dict[str, Tuple[str, float]] = {
    "person name or individual": ("Identity", 0.34),
    "personal alias or former name": ("Identity", 0.34),
    "family member or emergency contact": ("Relationships", 0.34),
    "personal identification number or government id": ("IDs", 0.36),
    "employment or student or membership id": ("IDs", 0.36),
    "contact phone or email or social handle": ("Contact", 0.34),
    "residential or mailing address": ("Address", 0.34),
    "bank account or payment card or salary": ("Financial", 0.36),
    "medical condition or patient record or blood group": ("Health", 0.36),
    "biometric or signature or license": ("Identity", 0.36),
    "digital username or password or ip address": ("Credentials", 0.38),
    "personally identifiable information": ("Other personal information", 0.33),
    "personal identifier or code": ("IDs", 0.34),
    "personal detail or attribute": ("Other personal information", 0.33),
}

# Pass 2: Focused semantic label groups with category-tuned thresholds so each batch fits DeBERTa's token window.
GLINER_ENTITY_GROUPS: Tuple[Tuple[float, Dict[str, str]], ...] = (
    (0.35, {
        "person name": "Identity",
        "full name": "Identity",
        "former name or alias": "Identity",
        "abbreviated name or initial": "Identity",
        "date of birth": "Identity",
        "age": "Identity",
        "gender": "Identity",
        "nationality": "Identity",
        "occupation or job title": "Employment",
        "professional role or designation": "Employment",
        "marital status": "Identity",
        "signature": "Identity",
        "emergency contact": "Relationships",
        "spouse or partner": "Relationships",
        "parent or guardian": "Relationships",
        "next of kin": "Relationships",
        "beneficiary": "Relationships",
    }),
    (0.36, {
        "phone number": "Contact",
        "work email or direct phone": "Contact",
        "email address": "Contact",
        "fax number": "Contact",
        "home or street address": "Address",
        "residential address": "Address",
        "clinic or workplace address": "Address",
        "postal or zip code": "Address",
        "place of birth": "Address",
        "website or social profile": "Digital identifiers",
        "username": "Digital identifiers",
        "password": "Credentials",
        "ip address": "Digital identifiers",
        "vehicle registration": "IDs",
        "biometric identifier": "Biometric",
    }),
    (0.38, {
        "passport number": "IDs",
        "national id number": "IDs",
        "social security number": "IDs",
        "aadhaar number": "IDs",
        "pan card number": "IDs",
        "driver license number": "IDs",
        "voter id": "IDs",
        "taxpayer id": "IDs",
        "employee id": "IDs",
        "student id": "Education",
        "patient or medical record id": "Medical",
        "professional license number": "IDs",
        "bank account number": "Financial",
        "iban": "Financial",
        "ifsc or swift code": "Financial",
        "credit or debit card number": "Financial",
        "card ending digits": "Financial",
        "upi id": "Financial",
        "salary or compensation": "Financial",
        "insurance policy number": "Medical",
        "medical condition or diagnosis": "Medical",
        "medication": "Medical",
        "blood group": "Medical",
    }),
)

GLINER_LABEL_TO_CATEGORY: Dict[str, str] = {
    **{lbl: cat for lbl, (cat, _) in GLINER_PASS1_BROAD_LABELS.items()},
    **{
        lbl: cat
        for _, grp in GLINER_ENTITY_GROUPS
        for lbl, cat in grp.items()
    },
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
    "department", "dept", "heading", "document type",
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
    "po number", "order number", "helpdesk", "switchboard", "bank support", "desk extension",
    "extension", "ext", "emergency services", "unit", "gate", "room", "sheet", "batch",
    "internal ticket", "form", "prepared",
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


def _is_non_pii_or_label(val: str, full_text: str = "", line_label: str = "", start: int = -1, end: int = -1) -> bool:
    """Reject form field labels, non-personal dates/currency amounts, email-prefix fragments, and label tokens preceding a colon."""
    cleaned = re.sub(r"\s+", " ", (val or "").strip()).rstrip(":").strip()
    if len(cleaned) < 2:
        return True
    low = cleaned.lower()
    if low in _GENERIC_FIELD_LABELS:
        return True
    lbl_low = re.sub(r"\s+", " ", (line_label or "").strip()).rstrip(":").strip().lower()
    if lbl_low and lbl_low in _NON_PERSONAL_LINE_LABELS:
        return True
    # Reject fragments that are prefixes/substrings inside an email or UPI token (e.g. 'sonal' inside 'sonal.k@example.test')
    if full_text and start >= 0 and end > start and "@" in full_text[max(0, start - 30) : min(len(full_text), end + 40)]:
        line_lo = full_text.rfind("\n", 0, start) + 1
        line_hi = full_text.find("\n", end)
        if line_hi == -1:
            line_hi = len(full_text)
        line_str = full_text[line_lo:line_hi]
        for tok in line_str.split():
            if "@" in tok and low in tok.lower() and low != tok.strip(".,;:()[]").lower():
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

    @staticmethod
    def _reconcile_overlapping_spans(candidates: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Resolve overlapping GLiNER spans across chunks/passes, keeping the more specific or higher-scored span."""
        if not candidates:
            return []
        # Sort by: specific pass first, then higher confidence, then longer span
        ordered = sorted(
            candidates,
            key=lambda x: (
                1 if x.get("detection_pass") == "pass2_specific" else 0,
                float(x.get("confidence", 0.0)),
                int(x.get("end", 0)) - int(x.get("start", 0)),
            ),
            reverse=True,
        )
        kept: List[Dict[str, Any]] = []
        for cand in ordered:
            cs, ce = int(cand.get("start", 0)), int(cand.get("end", 0))
            c_len = max(1, ce - cs)
            c_val_low = str(cand.get("value") or "").strip().lower()
            overlapped = False
            for prev in kept:
                ps, pe = int(prev.get("start", 0)), int(prev.get("end", 0))
                inter = max(0, min(ce, pe) - max(cs, ps))
                if inter > 0:
                    shorter = max(1, min(c_len, max(1, pe - ps)))
                    if (inter / shorter) >= 0.6 or c_val_low == str(prev.get("value") or "").strip().lower():
                        overlapped = True
                        break
            if not overlapped:
                kept.append(cand)
        kept.sort(key=lambda x: (int(x.get("start", 0)), int(x.get("end", 0))))
        return kept

    def predict_entities(
        self,
        text: str,
        labels: Optional[List[str]] = None,
        threshold: Optional[float] = None,
    ) -> List[Dict[str, Any]]:
        settings = get_app_settings()
        if not settings.HF_GLINER_ENABLED or not (text or "").strip():
            return []

        extra_labels = _load_extra_labels_from_env()
        pass_batches: List[Tuple[str, float, List[str]]] = []
        if labels:
            t_custom = float(threshold if threshold is not None else 0.38)
            for i in range(0, len(labels), 16):
                pass_batches.append(("pass2_specific", t_custom, labels[i : i + 16]))
        else:
            # Pass 1: Broad high-recall PII detection
            broad_labels = list(GLINER_PASS1_BROAD_LABELS.keys())
            pass_batches.append(("pass1_broad", float(threshold if threshold is not None else 0.34), broad_labels))
            # Pass 2: Specific targeted PII detection with category-tuned thresholds
            for grp_thresh, grp_map in GLINER_ENTITY_GROUPS:
                t_eff = float(threshold if threshold is not None else grp_thresh)
                pass_batches.append(("pass2_specific", t_eff, list(grp_map.keys())))
            if extra_labels:
                pass_batches.append(("pass2_specific", float(threshold if threshold is not None else 0.38), extra_labels[:16]))

        labels_sig = "|".join(f"{p}:{t}:{','.join(b)}" for p, t, b in pass_batches)
        cache_key = hashlib.sha256(f"{labels_sig}\n{text}".encode("utf-8", errors="ignore")).hexdigest()
        cached = self._text_cache.get(cache_key)
        if cached is not None:
            return [dict(item) for item in cached]
        if not self._ensure_loaded():
            return []

        chunk_size = 750
        overlap = 180
        chunks: List[Tuple[int, str]] = []
        idx = 0
        text_len = len(text)
        while idx < text_len:
            end_idx = min(text_len, idx + chunk_size)
            # Snap chunk end to a whitespace/newline boundary so tokens are never sliced in half
            if end_idx < text_len:
                ws_idx = max(text.rfind("\n", idx + chunk_size // 2, end_idx), text.rfind(" ", idx + chunk_size // 2, end_idx))
                if ws_idx > idx + 100:
                    end_idx = ws_idx + 1
            chunks.append((idx, text[idx:end_idx]))
            if end_idx >= text_len:
                break
            next_idx = max(idx + 1, end_idx - overlap)
            if next_idx > 0 and next_idx < text_len and not text[next_idx - 1].isspace():
                ws_back = max(text.rfind("\n", idx, next_idx), text.rfind(" ", idx, next_idx))
                if ws_back >= idx:
                    next_idx = ws_back + 1
            idx = next_idx

        raw_candidates: List[Dict[str, Any]] = []
        seen_exact = set()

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

            with torch.inference_mode():
                for pass_name, pass_thresh, batch_labels in pass_batches:
                    if hasattr(self._model, "inference") and len(unique_texts) > 1:
                        uniq_preds = self._model.inference(unique_texts, batch_labels, threshold=pass_thresh, batch_size=8)
                    else:
                        uniq_preds = [self._model.predict_entities(ut, batch_labels, threshold=pass_thresh) for ut in unique_texts]
                    for c_i, uid in enumerate(chunk_uidxs):
                        offset = chunks[c_i][0]
                        for ent in uniq_preds[uid] or []:
                            val = str(ent.get("text") or "").strip()
                            lbl = str(ent.get("label") or "").strip().lower()
                            if not val or not lbl:
                                continue
                            g_start = offset + int(ent.get("start", 0))
                            g_end = offset + int(ent.get("end", 0))
                            line_label = _extract_preceding_line_label(text, g_start)
                            if _is_non_pii_or_label(val, text, line_label=line_label, start=g_start, end=g_end):
                                continue
                            exact_key = (pass_name, lbl, val.lower(), g_start // 12)
                            if exact_key in seen_exact:
                                continue
                            seen_exact.add(exact_key)
                            score = round(float(ent.get("score", 0.5)), 4)
                            raw_candidates.append(
                                {
                                    "label": line_label or lbl.title(),
                                    "original_label": line_label or None,
                                    "entity_type": lbl,
                                    "value": val,
                                    "original_value": val,
                                    "personal_category": GLINER_LABEL_TO_CATEGORY.get(lbl, "Identity"),
                                    "confidence": score,
                                    "detection_confidence": score,
                                    "detection_pass": pass_name,
                                    "start": g_start,
                                    "end": g_end,
                                    "source": "gliner",
                                }
                            )
        except Exception as exc:
            logger.warning(f"GLiNER inference failed cleanly: {exc}")
            return []

        results = self._reconcile_overlapping_spans(raw_candidates)
        self._text_cache[cache_key] = [dict(r) for r in results]
        if len(self._text_cache) > 512:
            self._text_cache.popitem(last=False)

        logger.info(
            f"GLiNER multi-pass inference executed: model={self.model_id} chunks={len(chunks)} "
            f"passes={len(pass_batches)} raw={len(raw_candidates)} reconciled={len(results)}"
        )
        return results
