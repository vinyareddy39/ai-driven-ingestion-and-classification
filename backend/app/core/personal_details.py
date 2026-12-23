"""Single-Pass Document Extraction + Personal-Information Classification & Masking.

Extracts every field on every page in a single pass with:
  {label, value, section, is_personal, personal_category, confidence, page}
and keeps line-item tables together as table rows.

Personal Information screen is a filtered view of these extracted fields
(is_personal == True) merged with persisted user overrides.
"""

import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import logging
import os
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

import requests

logger = logging.getLogger("core.personal_details")

MULTIPAGE_LIMITS = {
    "MAX_PAGES_PER_RUN": int(os.getenv("MAX_PAGES_PER_FILE", "20")),
    "MAX_FILE_SIZE_MB": int(os.getenv("MAX_FILE_SIZE_MB", "50")),
    "PAGE_CONCURRENCY": int(os.getenv("PAGE_CONCURRENCY", "4")),
    "PER_PAGE_TIMEOUT_SEC": float(os.getenv("PER_PAGE_TIMEOUT_SEC", "20.0")),
}

PERSONAL_CATEGORIES = (
    "Identity",
    "IDs",
    "Contact",
    "Address",
    "Financial",
    "Health",
    "Relationships",
    "Credentials",
)

SENSITIVE_CATEGORIES = {
    "IDs",
    "Contact",
    "Address",
    "Financial",
    "Health",
    "Credentials",
}

SENSITIVE_LABEL_KEYWORDS = (
    "birth",
    "dob",
    "naissance",
    "nacimiento",
    "geburt",
    "nascita",
    "ssn",
    "social security",
    "aadhaar",
    "pan",
    "passport",
    "licence",
    "license",
    "tax id",
    "national id",
    "voter id",
    "visa",
    "permit",
    "policy",
    "patient id",
    "member id",
    "employee id",
    "student id",
    "phone",
    "mobile",
    "cell",
    "telephone",
    "email",
    "e-mail",
    "handle",
    "address",
    "account",
    "iban",
    "routing",
    "card",
    "upi",
    "salary",
    "income",
    "diagnosis",
    "condition",
    "prescription",
    "medication",
    "allergy",
    "allergies",
    "insurance",
    "blood",
    "religion",
    "caste",
    "ethnicity",
    "biometric",
    "username",
    "password",
    "security answer",
)

PLACEHOLDER_VALUES = {
    "",
    "none",
    "n/a",
    "na",
    "null",
    "nil",
    "not found",
    "not available",
    "signature missing",
    "missing",
    "-",
    "--",
    "---",
}

CATCH_ALL_LABELS = {"title", "heading", "item", "field", "text", "value", "document type", "doc type", "document_type", "page number", "page"}

NON_PERSONAL_LABEL_PATTERNS = re.compile(
    r"^(?:job\s*title|role|position|designation|employer|company(?:\s*name)?|"
    r"organi[sz]ation|vendor|supplier|merchant|skills?|education|degree|"
    r"university|college|school|start\s*date|joining\s*date|end\s*date|"
    r"invoice\s*(?:no|number|#)|order\s*(?:no|number|#)|receipt\s*(?:no|number|#)|"
    r"subtotal|tax|total|amount\s*due|payment\s*terms|invoice\s*date|due\s*date|"
    r"meeting\s*date|statement\s*period|closing\s*balance|opening\s*balance)$",
    re.IGNORECASE,
)

SINGLE_PASS_SYSTEM_PROMPT = """You are a precise Document Extraction & Personal-Information Classification system.
Extract EVERY detail on EVERY page in ONE pass. Return strict JSON with keys "document_type", "fields", and "tables":

{
  "document_type": "Short descriptive type from content (use 'Email / Message / Letter' for correspondence, or standard types like 'Invoice', 'Receipt', 'Contract / Agreement', 'Meeting Notes', 'Bank Statement', 'ID Document', 'Resume / CV', 'Medical Report', or a specific descriptive name like 'Complaint Email', 'Rental Agreement')",
  "fields": [
    {
      "label": "Exact complete label printed in the document (keep the document's own wording in its original language without shortening or rewriting; if no label is printed, create a short descriptive one from the value's meaning; NEVER use catch-alls like 'Title', 'Heading', 'Name', or 'Item')",
      "value": "Exact substring copied from the document text (never invent, never use 'Not found' or 'Missing')",
      "section": "Section heading for grouping (e.g. 'Overview', 'Identity', 'Contact', 'Billing'), NOT a standalone field",
      "is_personal": true or false,
      "personal_category": "Identity" | "IDs" | "Contact" | "Address" | "Financial" | "Health" | "Relationships" | "Credentials" | null,
      "person_group": "Role or full name of the individual this personal item belongs to (e.g. 'Party 1', 'Party 2', 'Witness 1', 'Applicant', or the person's name) when is_personal is true, else null",
      "confidence": 0.0 to 1.0,
      "page": 1-based integer
    }
  ],
  "tables": [
    {
      "headers": ["Col1", "Col2", ...],
      "rows": [{"Col1": "...", "Col2": "..."}],
      "page": 1-based integer
    }
  ]
}

EXTRACTION RULES:
1. Extract every key detail on every page as ONE label + ONE value.
2. Keep related line-item entries / transactions / repeated tabular rows TOGETHER in "tables" (each row = one object), NOT split into separate fields.
3. Do NOT extract section headings, document-type banners (e.g. 'Document Type'), or page numbers as fields; use section headings only in "section".
4. Copy values EXACTLY and COMPLETELY as written (full phone numbers including brackets/country code like "(555) 010-2000", complete addresses with city/state/postcode).
5. If a single field contains two distinct values (e.g. "Emergency Contact: Jane Doe, (555) 010-3000"), output separate clean items ("Emergency Contact Name": "Jane Doe", "Emergency Contact Phone": "(555) 010-3000").

PERSONAL INFORMATION RULES (is_personal = true):
- Identity: full name, other names, date of birth, age, gender, nationality, marital status, photo/signature mention, parents' or family members' names.
- IDs: national ID, SSN, Aadhaar, PAN, passport, driving licence, voter ID, tax ID, visa/permit numbers, employee/student/patient/member/policy IDs.
- Contact: personal phone numbers, personal email, social media handles.
- Address: home, mailing, or residential addresses (NEVER business/office/store/cafe addresses).
- Financial: bank account, IBAN, card numbers, UPI IDs, salary or income of an individual.
- Health: medical conditions, diagnoses, prescriptions, allergies, insurance details, religion, caste, ethnicity, biometric data.
- Relationships: emergency contacts, next of kin, references, signatories and witnesses (name and role as written).
- Credentials: usernames, passwords, security answers.

NOT PERSONAL (is_personal = false, personal_category = null):
- Company or organisation names, business addresses and business phone numbers
- Job titles and roles (when NOT a signatory/witness), employers, employment or education history and their dates (including Start Date, Joining Date, End Date), skills
- Products, items, prices, totals, invoice/order numbers, and the document's own dates (Invoice Date, Due Date, Meeting Date, Receipt Date).
When unsure if a field is personal, set confidence < 0.70.
"""


_ID_TYPE_LABELS = ("id type", "document type", "licence type", "license type", "card type", "proof of identity")
_ID_KIND_WORDS = re.compile(
    r"^(?:driving\s+licen[cs]e|driver'?s?\s+licen[cs]e|passport|national\s+id|aadhaar(?:\s+card)?|"
    r"pan(?:\s+card)?|voter\s+id|tax\s+id|identity\s+card|visa|residence\s+permit)$",
    re.IGNORECASE,
)


def _is_sensitive_item(label: str, category: Optional[str], value: str = "") -> bool:
    lbl = (label or "").lower()
    v = (value or "").strip()
    # Mask the value/number, never a field that only names the kind of ID/document
    if any(k in lbl for k in _ID_TYPE_LABELS) or (v and not any(ch.isdigit() for ch in v) and _ID_KIND_WORDS.match(v)):
        return False
    if category in SENSITIVE_CATEGORIES:
        return True
    return any(k in lbl for k in SENSITIVE_LABEL_KEYWORDS)


def _strip_postcode(segment: str) -> str:
    # Remove UK, US, EU, Indian postcodes/zip codes while keeping city/state/country
    s = re.sub(r"\b[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2}\b", "", segment, flags=re.I)
    s = re.sub(r"\b\d{5}(?:-\d{4})?\b", "", s)
    s = re.sub(r"\b\d{6}\b", "", s)
    return re.sub(r"\s+", " ", s).strip(" ,-")


def _mask_alnum_keep_tail(s: str, keep_tail: int = 4) -> str:
    """Mask alphanumeric characters in-place keeping separators and trailing `keep_tail` alnum chars."""
    alnum_positions = [i for i, ch in enumerate(s) if ch.isalnum()]
    if not alnum_positions:
        return s
    keep = min(keep_tail, max(0, len(alnum_positions) - 2)) if len(alnum_positions) > 4 else 0
    to_mask = set(alnum_positions[: len(alnum_positions) - keep])
    return "".join("*" if i in to_mask else ch for i, ch in enumerate(s))


def mask_personal_value(label: str, category: Optional[str], value: str) -> str:
    """Consistently mask sensitive personal values in-place without removing any part of the value."""
    v = str(value or "").strip()
    if not v or not _is_sensitive_item(label, category, v):
        return v

    lbl = (label or "").lower()
    cat = category or ""

    if "@" in v and ("email" in lbl or cat == "Contact"):
        local, domain = v.split("@", 1)
        masked_local = (local[0] + re.sub(r"[A-Za-z0-9._%+-]", "*", local[1:])) if len(local) > 1 else "*"
        if "." in domain:
            dom_name, tld = domain.rsplit(".", 1)
            masked_dom = (
                (dom_name[0] + re.sub(r"[A-Za-z0-9-]", "*", dom_name[1:])) if len(dom_name) > 1 else "*"
            ) + "." + tld
        else:
            masked_dom = re.sub(r"[A-Za-z0-9-]", "*", domain)
        return f"{masked_local}@{masked_dom}"

    if "address" in lbl or cat == "Address":
        parts = [p for p in v.split(",")]
        if len(parts) > 1:
            # Mask street (first segment) in-place, and mask postcodes/digits in remaining segments in-place
            masked_first = re.sub(r"[A-Za-z0-9]", "*", parts[0])
            masked_rest = []
            for p in parts[1:]:
                mp = re.sub(r"\b[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2}\b", lambda m: re.sub(r"[A-Za-z0-9]", "*", m.group(0)), p, flags=re.I)
                mp = re.sub(r"\d", "*", mp)
                masked_rest.append(mp)
            return masked_first + "," + ",".join(masked_rest)
        return re.sub(r"[A-Za-z0-9]", "*", v)

    if any(k in lbl for k in ("birth", "dob", "naissance", "nacimiento", "geburt", "nascita")):
        return re.sub(r"\d", "*", v)

    if cat in ("Health", "Credentials") or any(k in lbl for k in ("password", "secret", "diagnosis", "prescription", "condition", "allergy")):
        return re.sub(r"\S", "*", v)

    return _mask_alnum_keep_tail(v, keep_tail=4)


def _extract_pages_text_fallback(stored_path: str) -> Dict[int, str]:
    if not stored_path or not os.path.exists(stored_path):
        return {}
    try:
        from app.core.layout_extractor import LayoutAwareExtractor
        ext = LayoutAwareExtractor()
        out = ext.extract_from_file(stored_path)
        return dict(out.pages_text or {})
    except Exception as e:
        logger.debug(f"Fallback text extraction failed: {e}")
        return {}


def _render_page_images_b64(stored_path: str, page_nums: Optional[List[int]] = None, max_pages: int = 20) -> List[Tuple[int, str, str]]:
    if not stored_path or not os.path.exists(stored_path):
        return []
    ext = os.path.splitext(stored_path)[1].lower()
    results: List[Tuple[int, str, str]] = []
    try:
        if ext in (".tif", ".tiff"):
            import io
            from PIL import Image, ImageSequence
            with Image.open(stored_path) as pil_img:
                target_set = set(page_nums) if page_nums else None
                for idx, frame in enumerate(ImageSequence.Iterator(pil_img), start=1):
                    if target_set is not None and idx not in target_set:
                        continue
                    if target_set is None and idx > max_pages:
                        break
                    buf = io.BytesIO()
                    frame.convert("RGB").save(buf, format="PNG")
                    results.append((idx, "image/png", base64.b64encode(buf.getvalue()).decode("ascii")))
        elif ext in (".png", ".jpg", ".jpeg", ".webp", ".bmp"):
            if page_nums and 1 not in page_nums:
                return []
            with open(stored_path, "rb") as f:
                raw = f.read()
            mime = "image/png" if ext == ".png" else "image/jpeg"
            results.append((1, mime, base64.b64encode(raw).decode("ascii")))
        elif ext == ".pdf":
            import fitz
            doc = fitz.open(stored_path)
            target_indices = [p - 1 for p in page_nums if 1 <= p <= len(doc)] if page_nums else list(range(min(len(doc), max_pages)))
            pdf_dpi = max(72, int(os.getenv("OCR_DPI", "100") or 100))
            for idx in target_indices:
                pix = doc[idx].get_pixmap(dpi=pdf_dpi)
                results.append((idx + 1, "image/jpeg", base64.b64encode(pix.tobytes("jpeg", jpg_quality=75)).decode("ascii")))
            doc.close()
    except Exception as e:
        logger.debug(f"Could not render page images for {stored_path}: {e}")
    return results


def _build_document_prompt(pages_text: Dict[int, str]) -> str:
    if not pages_text:
        return "No OCR text available; inspect the attached page image(s) carefully and return strict JSON {\"fields\": [...], \"tables\": [...]}."
    chunks = []
    for pnum in sorted(pages_text.keys()):
        txt = (pages_text[pnum] or "").strip()
        chunks.append(f"--- PAGE {pnum} ---\n{txt}")
    return "DOCUMENT CONTENT:\n" + "\n\n".join(chunks) + '\n\nReturn strict JSON: {"fields": [...], "tables": [...]}'


def _parse_single_pass_json(raw_text: str) -> Optional[Dict[str, Any]]:
    if not raw_text:
        return None
    txt = raw_text.strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*", "", txt)
        txt = re.sub(r"\s*```$", "", txt)
    try:
        parsed = json.loads(txt)
    except Exception:
        m = re.search(r"\{.*\}", txt, re.DOTALL)
        if not m:
            return None
        try:
            parsed = json.loads(m.group(0))
        except Exception:
            return None

    if isinstance(parsed, dict) and isinstance(parsed.get("fields"), list):
        return {
            "document_type": str(parsed.get("document_type") or "").strip() or None,
            "fields": parsed.get("fields", []),
            "tables": parsed.get("tables", []) if isinstance(parsed.get("tables"), list) else [],
        }
    if isinstance(parsed, dict) and isinstance(parsed.get("items"), list):
        return {"document_type": None, "fields": parsed.get("items", []), "tables": []}
    return None


def _external_ai_allowed() -> bool:
    from app.core.privacy import is_external_ai_allowed

    return is_external_ai_allowed()


_PII_MASK_PATTERNS: List[Tuple[str, re.Pattern]] = [
    ("EMAIL", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    ("GSTIN", re.compile(r"\b\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]\b")),
    ("PAN", re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")),
    ("IFSC", re.compile(r"\b[A-Z]{4}0[A-Z0-9]{6}\b")),
    ("VOTER", re.compile(r"\b[A-Z]{3}\d{7}\b")),
    ("PASSPORT", re.compile(r"\b[A-Z]\d{7}\b")),
    ("AADHAAR", re.compile(r"\b\d{4}[\s-]\d{4}[\s-]\d{4}\b")),
    ("PHONE", re.compile(r"(?:\+?\d{1,3}[\s-]?)?\(?\d{3,5}\)?[\s-]?\d{3,4}[\s-]?\d{4}\b")),
    ("ACCOUNT", re.compile(r"\b\d{9,18}\b")),
    ("DATE", re.compile(r"\b(?:\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|\d{4}[/-]\d{1,2}[/-]\d{1,2})\b")),
]
_LABELED_PII_RE = re.compile(
    r"(?im)^(\s*(?:full\s+name|name|patient\s+name|customer\s+name|account\s+holder|applicant|address|present\s+address|residential\s+address)\s*[:\-]\s*)(.+)$"
)
_SENTENCE_NAME_RE = re.compile(
    r"(?m)\b(I,\s+|Dear\s+|Mr\.?\s+|Mrs\.?\s+|Ms\.?\s+|Dr\.?\s+|Signed\s+by\s+|S/o\s+|D/o\s+|W/o\s+)([A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2})"
)


def mask_pii_for_external_ai(text: str) -> Tuple[str, Dict[str, str]]:
    """Replace structured PII and labeled names/addresses with reversible placeholders before external AI calls."""
    if not text:
        return text, {}
    token_map: Dict[str, str] = {}
    counters: Dict[str, int] = {}

    def _tok(kind: str, raw_val: str) -> str:
        val = raw_val.strip()
        if not val:
            return raw_val
        for existing_tok, existing_val in token_map.items():
            if existing_val == val:
                return existing_tok
        idx = counters.get(kind, 0) + 1
        counters[kind] = idx
        placeholder = f"[{kind}_{idx}]"
        token_map[placeholder] = val
        return placeholder

    masked = text
    for kind, pattern in _PII_MASK_PATTERNS:
        masked = pattern.sub(lambda m, k=kind: _tok(k, m.group(0)), masked)

    def _label_sub(m: re.Match) -> str:
        prefix, val = m.group(1), m.group(2).strip()
        if not val or val.startswith("["):
            return m.group(0)
        kind = "ADDR" if "address" in prefix.lower() else "NAME"
        return prefix + _tok(kind, val)

    masked = _LABELED_PII_RE.sub(_label_sub, masked)
    masked = _SENTENCE_NAME_RE.sub(
        lambda m: m.group(1) + _tok("NAME", m.group(2)),
        masked,
    )
    return masked, token_map


def unmask_pii_from_external_ai(obj: Any, token_map: Dict[str, str]) -> Any:
    """Restore reversible PII placeholders in an external AI JSON response."""
    if not token_map:
        return obj
    if isinstance(obj, str):
        out = obj
        for placeholder, real_val in token_map.items():
            if placeholder in out:
                out = out.replace(placeholder, real_val)
        return out
    if isinstance(obj, list):
        return [unmask_pii_from_external_ai(item, token_map) for item in obj]
    if isinstance(obj, dict):
        return {k: unmask_pii_from_external_ai(v, token_map) for k, v in obj.items()}
    return obj


def _should_mask_external_ai() -> bool:
    return os.getenv("MASK_PII_BEFORE_EXTERNAL_AI", "true").strip().lower() in ("1", "true", "yes")


def _call_groq_json(doc_prompt: str) -> Optional[Dict[str, Any]]:
    if not _external_ai_allowed():
        return None
    api_key = os.getenv("GROQ_API_KEY", "").strip()
    if not api_key:
        return None
    prompt_to_send, token_map = mask_pii_for_external_ai(doc_prompt) if _should_mask_external_ai() else (doc_prompt, {})
    models = []
    env_model = os.getenv("GROQ_MODEL", "").strip()
    if env_model:
        models.append(env_model)
    for m in ("qwen/qwen3.8-27b", "openai/gpt-oss-120b", "openai/gpt-oss-20b"):
        if m not in models:
            models.append(m)

    for model in models:
        try:
            resp = requests.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={
                    "model": model,
                    "messages": [
                        {"role": "system", "content": SINGLE_PASS_SYSTEM_PROMPT},
                        {"role": "user", "content": prompt_to_send},
                    ],
                    "temperature": 0.0,
                    "response_format": {"type": "json_object"},
                },
                timeout=25,
            )
            if resp.status_code == 200:
                content = resp.json()["choices"][0]["message"]["content"]
                parsed = _parse_single_pass_json(content)
                if parsed is not None:
                    return unmask_pii_from_external_ai(parsed, token_map)
            else:
                logger.debug(f"Groq {model} returned {resp.status_code}: {resp.text[:160]}")
        except Exception as e:
            logger.debug(f"Groq {model} error: {e}")
    return None


def _call_gemini_json(doc_prompt: str, page_images: List[Tuple[int, str, str]]) -> Optional[Dict[str, Any]]:
    if not _external_ai_allowed():
        return None
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None
    models = []
    env_model = os.getenv("GEMINI_MODEL", "").strip()
    if env_model:
        models.append(env_model)
    for m in ("gemini-3.1-flash-lite", "gemini-flash-latest", "gemini-3-flash-preview"):
        if m not in models:
            models.append(m)

    mask_enabled = _should_mask_external_ai()
    prompt_to_send, token_map = mask_pii_for_external_ai(doc_prompt) if mask_enabled else (doc_prompt, {})
    parts: List[Dict[str, Any]] = [{"text": SINGLE_PASS_SYSTEM_PROMPT + "\n\n" + prompt_to_send}]
    if not mask_enabled:
        for _pnum, mime, b64 in page_images[:4]:
            parts.append({"inline_data": {"mime_type": mime, "data": b64}})

    for model in models:
        try:
            resp = requests.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}",
                json={
                    "contents": [{"parts": parts}],
                    "generationConfig": {
                        "temperature": 0.0,
                        "response_mime_type": "application/json",
                    },
                },
                timeout=18,
            )
            if resp.status_code == 200:
                data = resp.json()
                cands = data.get("candidates") or []
                if cands:
                    text = cands[0].get("content", {}).get("parts", [{}])[0].get("text", "")
                    parsed = _parse_single_pass_json(text)
                    if parsed is not None:
                        return unmask_pii_from_external_ai(parsed, token_map)
            else:
                logger.debug(f"Gemini {model} returned {resp.status_code}: {resp.text[:160]}")
        except Exception as e:
            logger.debug(f"Gemini {model} error: {e}")
    return None


def _norm_for_match(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s@.+()/,-]", " ", (s or "").lower())).strip()


def _value_in_source_text(value: str, pages_text: Dict[int, str]) -> bool:
    """Verify extracted value appears in the source text (when source text is available)."""
    combined = "\n".join(str(v or "") for v in pages_text.values()).strip()
    if len(combined) < 15:
        return True

    norm_src = _norm_for_match(combined)
    norm_val = _norm_for_match(value)
    if not norm_val:
        return False
    if norm_val in norm_src:
        return True

    tokens = [t for t in re.findall(r"[a-z0-9]+", norm_val) if len(t) >= 2]
    if not tokens:
        return norm_val in norm_src
    hits = sum(1 for t in tokens if t in norm_src)
    return (hits / len(tokens)) >= 0.8


def _luhn_ok(digits: str) -> bool:
    if not digits.isdigit() or not (13 <= len(digits) <= 19):
        return False
    total = 0
    for idx, ch in enumerate(reversed(digits)):
        d = int(ch)
        if idx % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


_EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]{2,}$")
_PHONE_FMT_RE = re.compile(r"^(?:\+?\d|\(\d)[\d\s().-]{6,18}\d$")
_DATE_RE = re.compile(
    r"^(?:\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|\d{4}[/-]\d{1,2}[/-]\d{1,2}|"
    r"\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{4}|"
    r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2},?\s+\d{4})$",
    re.IGNORECASE,
)


def validate_label_value_consistency(label: str, value: str) -> str:
    """Keep the document's own complete label; only fix when empty or explicitly contradicting the value's form."""
    lbl = (label or "").strip()
    lbl_low = lbl.lower()
    v = (value or "").strip()

    # Contradictory label keywords per value form
    contradicts_email = ("address", "date", "phone", "mobile", "amount", "total", "price")
    contradicts_date = ("email", "e-mail", "phone", "mobile", "address", "amount", "total", "price", "card", "account")
    contradicts_phone = ("address", "date", "email", "e-mail", "amount", "total", "price", "account", "iban", "card")
    contradicts_card = ("address", "date", "email", "e-mail", "phone", "mobile")

    # 1. Email value
    if _EMAIL_RE.match(v):
        if not lbl or any(k in lbl_low for k in contradicts_email):
            return "Email"
        return lbl

    # 2. Date value
    if _DATE_RE.match(v):
        if not lbl or any(k in lbl_low for k in contradicts_date):
            return "Date"
        return lbl

    # 3. Card number (13-19 digits with Luhn)
    digits_only = re.sub(r"[\s-]", "", v)
    if re.match(r"^(?:\d{4}[\s-]?){3,4}\d{1,4}$", v) and _luhn_ok(digits_only):
        if not lbl or any(k in lbl_low for k in contradicts_card):
            return "Card Number"
        return lbl

    # 4. Phone number (formatted phone, not SSN/date/price/account)
    pure_digits = re.sub(r"\D", "", v)
    has_phone_punct = bool(re.search(r"[()+]|\d{3}[-.\s]\d{3}[-.\s]\d{4}", v))
    is_ssn = bool(re.match(r"^\d{3}-\d{2}-\d{4}$", v))
    if not is_ssn and _PHONE_FMT_RE.match(v) and has_phone_punct and 7 <= len(pure_digits) <= 15:
        if not lbl or any(k in lbl_low for k in contradicts_phone):
            return "Phone"

    return lbl


def _normalize_category(raw_cat: Any, label: str, is_personal: bool) -> Optional[str]:
    if not is_personal:
        return None
    lbl = label.lower()

    # Financial UPI handles must never be downgraded to Contact/Email
    if any(k in lbl for k in ("upi", "vpa", "virtual payment")):
        return "Financial"

    # Relationships for emergency contacts / next of kin / family (never ID/document references)
    is_id_ref = any(k in lbl for k in ("document", "id", "passport", "pan", "aadhaar", "tax", "contractor", "employee", "member", "student", "patient", "license", "code", "customer", "recipient", "visitor"))
    if (
        any(k in lbl for k in ("emergency contact name", "next of kin", "spouse", "parent", "father", "mother", "relationship to", "personal reference", "character reference"))
        or ("reference" in lbl and not is_id_ref)
    ) and not any(k in lbl for k in ("phone", "mobile", "email")):
        return "Relationships"

    # Employment / professional role
    if any(k in lbl for k in ("designation", "job title", "professional role", "occupation", "position", "specialization", "specialty")) and "date" not in lbl:
        return "Employment"

    # Enforce consistent grouping across all documents by field meaning
    if any(k in lbl for k in ("phone", "mobile", "cell", "tel", "email", "e-mail", "handle", "social")):
        return "Contact"

    # A person's name is ALWAYS Identity, even in financial/banking contexts (e.g. "Account Holder")
    if any(k in lbl for k in ("holder", "signatory", "witness", "name", "applicant", "patient", "landlord", "tenant", "member", "sender", "recipient", "alias", "also known as", "emergency contact")) and not any(
        k in lbl for k in ("number", "id", "account", "iban", "card", "policy", "username", "code")
    ):
        return "Identity"
    if "account holder" in lbl or "cardholder" in lbl:
        return "Identity"

    if any(k in lbl for k in ("bank", "iban", "account", "card", "upi", "salary", "income", "ifsc", "swift")):
        return "Financial"
    if any(k in lbl for k in ("address", "clinic location", "workplace", "location", "residence")):
        return "Address"
    if any(k in lbl for k in ("ssn", "social security", "aadhaar", "pan", "passport", "licence", "license", "national id", "voter", "tax id", "tax identifier", "contractor code", "visa", "permit", "employee id", "student id", "patient id", "member id", "policy", "id reference", "document reference", "customer ref", "recipient ref", "vehicle", "registration")):
        return "IDs"
    if any(k in lbl for k in ("diagnosis", "condition", "prescription", "medication", "allergy", "allergies", "insurance", "blood", "religion", "caste", "ethnicity", "biometric")):
        return "Health"
    if any(k in lbl for k in ("username", "password", "security")):
        return "Credentials"

    cat = str(raw_cat or "").strip()
    aliases = {
        "government id": "IDs",
        "government ids": "IDs",
        "id": "IDs",
        "family/emergency": "Relationships",
        "family": "Relationships",
        "emergency": "Relationships",
        "medical": "Health",
    }
    cat = aliases.get(cat.lower(), cat)
    if cat in PERSONAL_CATEGORIES:
        if cat == "Financial" and any(k in lbl for k in ("holder", "name")):
            return "Identity"
        return cat

    return "Identity"


def looks_garbled_text(value: str, label: str = "", category: Optional[str] = None) -> bool:
    """Detect stray OCR symbols or impossible character mixes without silently altering values."""
    v = (value or "").strip()
    if not v:
        return False
    if any(ch in v for ch in ("|", "~", "^", "\ufffd", "\x00")):
        return True
    if re.search(r"[;,]{2,}", v):
        return True
    # Letter+digit mix inside words when not an ID, email, address, code, date, or credential
    lbl_low = (label or "").lower()
    is_code_like = (
        category in ("IDs", "Financial", "Credentials", "Address")
        or "@" in v
        or any(k in lbl_low for k in ("id", "code", "sku", "serial", "order", "invoice", "number", "no", "passport", "licence", "license", "address", "password", "username", "upi", "iban", "date", "dob"))
    )
    if not is_code_like:
        for tok in v.split():
            if re.search(r"[A-Za-z]", tok) and re.search(r"\d", tok) and not re.match(r"^\d+(?:st|nd|rd|th|mg|ml|kg|g|x\d+)$", tok, re.I):
                return True
    return False


def _clean_enclosing_punct(val: str) -> str:
    v = (val or "").strip()
    if (v.startswith("<") and v.endswith(">")) or (v.startswith("[") and v.endswith("]")):
        v = v[1:-1].strip()
    return v


def _split_compound_item(item: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Split compound values like 'Name <email@host>' or 'Name, (555) 010-2000' into separate clean items."""
    label = re.sub(r"\s+", " ", str(item.get("label") or "").strip()).rstrip(":").strip()
    value = _clean_enclosing_punct(re.sub(r"\s+", " ", str(item.get("value") or "").strip()))
    if not label or not value:
        return []

    # Case 1: "Full Name <email@domain.com>" or "Full Name, email@domain.com"
    m_email = re.match(r"^([A-Za-z][A-Za-z\s.'-]{1,50}?)\s*(?:,|;|\s)\s*<?([^\s@<>]+@[^\s@<>]+\.[^\s@<>]{2,})>?$", value)
    if m_email:
        name_part = m_email.group(1).strip(" ,;")
        email_part = _clean_enclosing_punct(m_email.group(2))
        base = re.sub(r"(?i)\s*(?:and\s+)?email$", "", label).strip() or "Contact"
        name_lbl = f"{base} Name" if "name" not in base.lower() else base
        email_lbl = f"{base} Email" if "email" not in base.lower() else base
        return [
            {**item, "label": name_lbl, "original_label": label, "added_by_app": True, "value": name_part, "personal_category": "Identity", "person_group": name_part},
            {**item, "label": email_lbl, "original_label": label, "added_by_app": True, "value": email_part, "personal_category": "Contact", "person_group": name_part},
        ]

    # Case 2: "Full Name, (555) 010-2000" or "Full Name, +44 7700 900123"
    m_phone = re.match(r"^([A-Za-z][A-Za-z\s.'-]{1,50}?)\s*(?:,|;|\s)\s*(\+?\(?\d[\d\s().-]{6,18}\d)$", value)
    if m_phone:
        name_part = m_phone.group(1).strip(" ,;")
        phone_part = m_phone.group(2).strip()
        base = re.sub(r"(?i)\s*(?:and\s+)?(?:phone|mobile)$", "", label).strip() or "Contact"
        name_lbl = f"{base} Name" if "name" not in base.lower() else base
        phone_lbl = f"{base} Phone" if "phone" not in base.lower() else base
        return [
            {**item, "label": name_lbl, "original_label": label, "added_by_app": True, "value": name_part, "personal_category": "Relationships" if "emergency" in base.lower() else "Identity", "person_group": name_part},
            {**item, "label": phone_lbl, "original_label": label, "added_by_app": True, "value": phone_part, "personal_category": "Contact", "person_group": name_part},
        ]

    return [{**item, "label": label, "original_label": label, "added_by_app": False, "value": value}]


def _check_digit_note(label: str, value: str, category: Optional[str]) -> Optional[str]:
    """Validate check digits (cards/IBAN) and return a note only; never removes or downgrades is_personal."""
    lbl_low = (label or "").lower()
    v = (value or "").strip()
    digits = re.sub(r"[\s-]", "", v)
    if ("card" in lbl_low or category == "Financial") and re.match(r"^(?:\d{4}[\s-]?){3,4}\d{1,4}$", v) and 13 <= len(digits) <= 19:
        if not _luhn_ok(digits):
            return "Check-digit note: card Luhn checksum did not pass"
    if "iban" in lbl_low and re.match(r"^[A-Z]{2}\d{2}[A-Z0-9]{10,30}$", v.replace(" ", "").upper()):
        try:
            from app.core.sensitive_detector import validate_mod97
            if not validate_mod97(v):
                return "Check-digit note: IBAN Mod-97 checksum did not pass"
        except Exception:
            pass
    return None


def deduplicate_personal_list(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Deduplicate identical personal items (e.g. body + signature) for the personal list count/panel."""
    deduped: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for it in items or []:
        lbl = str(it.get("label") or it.get("type") or "").strip().lower()
        val = str(it.get("value") or "").strip().lower()
        if not val:
            continue
        # Deduplicate by (label, value) or by (value) if same person & same value
        k = (lbl, val)
        if k not in deduped or float(it.get("confidence", 0)) > float(deduped[k].get("confidence", 0)):
            deduped[k] = it
    return list(deduped.values())


def validate_single_pass_fields(
    raw_fields: List[Dict[str, Any]],
    pages_text: Dict[int, str],
) -> List[Dict[str, Any]]:
    """Validate, split compound values, ground-check, enforce personal rules, and deduplicate all extracted fields."""
    cleaned: List[Dict[str, Any]] = []

    expanded_fields: List[Dict[str, Any]] = []
    for item in raw_fields or []:
        if isinstance(item, dict):
            expanded_fields.extend(_split_compound_item(item))

    for item in expanded_fields:
        label = re.sub(r"\s+", " ", str(item.get("label") or "").strip()).rstrip(":").strip()
        value = _clean_enclosing_punct(re.sub(r"\s+", " ", str(item.get("value") or "").strip()))
        section = re.sub(r"\s+", " ", str(item.get("section") or "Overview").strip()) or "Overview"

        if not label or not value:
            continue
        if value.lower() in PLACEHOLDER_VALUES or re.fullmatch(r"[_\-.]+", value):
            continue
        if value.lower().rstrip(":") == label.lower():
            continue
        if label.lower() in CATCH_ALL_LABELS:
            if label.lower() == "name" and bool(item.get("is_personal")):
                label = "Full Name"
            else:
                continue

        if not _value_in_source_text(value, pages_text):
            logger.debug(f"Dropped ungrounded field {label}={value!r}")
            continue

        label = validate_label_value_consistency(label, value)

        is_personal = bool(item.get("is_personal", False))
        # Enforce non-personal rule on job titles, start/end dates, skills, totals, invoice numbers, etc.
        if is_personal and NON_PERSONAL_LABEL_PATTERNS.match(label):
            is_personal = False

        cat = _normalize_category(item.get("personal_category") or item.get("category"), label, is_personal)

        try:
            conf = max(0.0, min(1.0, float(item.get("confidence", 0.90))))
        except Exception:
            conf = 0.90
        try:
            page_num = max(1, int(item.get("page", 1)))
        except Exception:
            page_num = 1

        person_group = re.sub(r"\s+", " ", str(item.get("person_group") or "").strip()) or None
        if not is_personal:
            person_group = None

        is_sens = is_personal and _is_sensitive_item(label, cat, value)
        garbled = looks_garbled_text(value, label, cat)
        cd_note = _check_digit_note(label, value, cat) if is_personal else None

        reasons: List[str] = []
        if conf < 0.85:
            reasons.append(f"Low confidence ({round(conf * 100)}%)")
        if garbled:
            reasons.append("Possible garbled characters")
        if cd_note:
            reasons.append(cd_note)
        needs_check = bool(reasons)
        check_reason = "; ".join(reasons) if reasons else None

        # Compute printed character offset on page so fields always stay in page reading order
        p_txt = (pages_text.get(page_num) or "").lower()
        pos_in_page = p_txt.find(value.lower())
        if pos_in_page < 0:
            pos_in_page = p_txt.find(label.lower())
        if pos_in_page < 0:
            pos_in_page = 10_000_000 + len(cleaned)

        cleaned.append({
            "label": label,
            "original_label": str(item.get("original_label") or label),
            "added_by_app": bool(item.get("added_by_app", False)),
            "type": label,
            "value": value,
            "section": section,
            "is_personal": is_personal,
            "personal_category": cat,
            "person_group": person_group,
            "category": cat or "Other",
            "masked_value": mask_personal_value(label, cat, value) if is_sens else value,
            "is_sensitive": is_sens,
            "page": page_num,
            "confidence": round(conf, 2),
            "review": needs_check,
            "check_reason": check_reason,
            "ocr_alternative": None,
            "_sort_key": (page_num, pos_in_page, len(cleaned)),
        })

    # Keep duplicates (e.g. body + signature) in printed order; only drop exact same-offset duplicate
    cleaned.sort(key=lambda x: x["_sort_key"])
    for it in cleaned:
        it.pop("_sort_key", None)
    return cleaned


def _detect_repeating_boilerplate(pages_text: Dict[int, str]) -> set:
    """Detect header/footer/boilerplate lines that repeat on >= 50% of pages (when >= 3 pages)."""
    if len(pages_text) < 3:
        return set()
    line_pages: Dict[str, set] = {}
    for pnum, txt in pages_text.items():
        for raw_ln in (txt or "").splitlines():
            # Strip trailing 'Page X of Y' so running headers with page numbers still match
            norm_ln = re.sub(r"\(?\bpage\s+\d+(?:\s*(?:of|/)\s*\d+)?\)?", "", raw_ln.strip(), flags=re.I).strip()
            if len(norm_ln) >= 6:
                line_pages.setdefault(norm_ln.lower(), set()).add(pnum)
    threshold = max(2, (len(pages_text) + 1) // 2)
    return {ln for ln, pset in line_pages.items() if len(pset) >= threshold}


def _strip_boilerplate_from_page(text: str, boilerplate: set) -> str:
    if not boilerplate or not text:
        return text
    kept = []
    for raw_ln in text.splitlines():
        norm_ln = re.sub(r"\(?\bpage\s+\d+(?:\s*(?:of|/)\s*\d+)?\)?", "", raw_ln.strip(), flags=re.I).strip().lower()
        if norm_ln in boilerplate:
            continue
        kept.append(raw_ln)
    return "\n".join(kept)


def _merge_multipage_results(
    page_outputs: Dict[int, Dict[str, Any]],
    pages_text: Dict[int, str],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Merge per-page fields and tables across page breaks (split addresses, continuing tables, dedup)."""
    all_fields: List[Dict[str, Any]] = []
    all_tables: List[Dict[str, Any]] = []

    for pnum in sorted(page_outputs.keys()):
        p_out = page_outputs[pnum]
        for fld in p_out.get("fields", []):
            fld["page"] = pnum
            all_fields.append(fld)
        for tbl in p_out.get("tables", []):
            tbl["page"] = tbl.get("page") or pnum
            # Merge continuing table from previous page if headers match
            if all_tables:
                prev_tbl = all_tables[-1]
                prev_h = [h.strip().lower() for h in prev_tbl.get("headers", [])]
                curr_h = [h.strip().lower() for h in tbl.get("headers", [])]
                if prev_h and prev_h == curr_h and int(tbl["page"]) == int(prev_tbl["page"]) + 1:
                    prev_tbl["rows"].extend(tbl.get("rows", []))
                    prev_tbl["page"] = prev_tbl["page"]
                    continue
            all_tables.append(tbl)

    # Join split addresses across consecutive pages (e.g. street on page p ending with ',' + city/zip on p+1)
    merged_fields: List[Dict[str, Any]] = []
    skip_indices = set()
    for idx, fld in enumerate(all_fields):
        if idx in skip_indices:
            continue
        if (fld.get("personal_category") == "Address" or "address" in fld.get("label", "").lower()):
            val = fld["value"].strip()
            if val.endswith(",") or not re.search(r"\d{4,6}", val):
                # Look for an address/location continuation on page + 1
                for j in range(idx + 1, len(all_fields)):
                    nxt = all_fields[j]
                    if nxt["page"] == fld["page"] + 1 and (
                        nxt.get("personal_category") == "Address"
                        or "address" in nxt.get("label", "").lower()
                        or re.match(r"^[A-Za-z\s]+,\s*[A-Z]{2}\s+\d{4,6}", nxt["value"].strip())
                    ):
                        sep = " " if val.endswith(",") else ", "
                        combined_val = f"{val}{sep}{nxt['value'].strip()}"
                        fld["value"] = combined_val
                        if fld.get("is_sensitive"):
                            fld["masked_value"] = mask_personal_value(fld["label"], fld.get("personal_category"), combined_val)
                        skip_indices.add(j)
                        break
        merged_fields.append(fld)

    # Keep duplicates across body/signature in extracted fields; sort by printed page order
    merged_fields.sort(key=lambda x: int(x.get("page") or 1))
    return merged_fields, all_tables


def _extract_single_page_unit(
    pnum: int,
    clean_page_text: str,
    orig_page_text: str,
    stored_path: str,
    timeout_sec: float,
) -> Dict[str, Any]:
    """Process one page with 1 automatic retry."""
    doc_prompt = _build_document_prompt({pnum: clean_page_text})
    total_len = len((orig_page_text or "").strip())
    ext_ai = _external_ai_allowed()
    page_images = _render_page_images_b64(stored_path, page_nums=[pnum]) if (ext_ai and stored_path and total_len < 120) else []

    last_err = None
    for attempt in range(2):
        try:
            raw: Optional[Dict[str, Any]] = None
            if page_images and total_len < 120:
                raw = _call_gemini_json(doc_prompt, page_images)
                if raw is None:
                    raw = _call_groq_json(doc_prompt)
            else:
                raw = _call_groq_json(doc_prompt)
                if raw is None:
                    if ext_ai and not page_images and stored_path:
                        page_images = _render_page_images_b64(stored_path, page_nums=[pnum])
                    raw = _call_gemini_json(doc_prompt, page_images)
            if raw is not None:
                fields = validate_single_pass_fields(raw.get("fields", []), {pnum: orig_page_text})
                for f in fields:
                    f["page"] = pnum
                tables = []
                for tbl in raw.get("tables", []) or []:
                    if isinstance(tbl, dict) and isinstance(tbl.get("headers"), list) and isinstance(tbl.get("rows"), list) and tbl["rows"]:
                        tables.append({
                            "headers": [str(h) for h in tbl["headers"]],
                            "rows": tbl["rows"],
                            "page": pnum,
                        })
                return {
                    "ok": True,
                    "page": pnum,
                    "document_type": raw.get("document_type"),
                    "fields": fields,
                    "tables": tables,
                }
        except Exception as e:
            last_err = str(e)
    if not ext_ai and last_err is None:
        return {"ok": True, "page": pnum, "document_type": None, "fields": [], "tables": []}
    return {"ok": False, "page": pnum, "error": last_err or "Page extraction failed", "fields": [], "tables": []}


def extract_all_fields_single_pass(
    pages_text: Dict[int, str],
    stored_path: str = "",
    page_nums: Optional[List[int]] = None,
    progress_cb: Optional[Callable[[int, int, int, List[Dict[str, Any]], List[Dict[str, Any]]], None]] = None,
) -> Dict[str, Any]:
    """Extract all validated fields (with is_personal) and line-item tables, processing multi-page files page-by-page in parallel."""
    if not pages_text and stored_path:
        pages_text = _extract_pages_text_fallback(stored_path)

    target_pages = sorted(page_nums if page_nums is not None else pages_text.keys())
    if not target_pages:
        target_pages = [1]

    # Single-page fast path
    if len(target_pages) == 1:
        pnum = target_pages[0]
        p_txt = pages_text.get(pnum, "")
        doc_prompt = _build_document_prompt({pnum: p_txt})
        page_images = _render_page_images_b64(stored_path, page_nums=[pnum]) if stored_path else []
        total_len = len((p_txt or "").strip())
        if page_images and total_len < 120:
            raw = _call_gemini_json(doc_prompt, page_images) or _call_groq_json(doc_prompt)
        else:
            raw = _call_groq_json(doc_prompt) or _call_gemini_json(doc_prompt, page_images)
        if raw is None:
            return {"document_type": None, "fields": [], "tables": [], "failed_pages": []}
        validated_fields = validate_single_pass_fields(raw.get("fields", []), {pnum: p_txt})
        for f in validated_fields:
            f["page"] = pnum
        tables = []
        for tbl in raw.get("tables", []) or []:
            if isinstance(tbl, dict) and isinstance(tbl.get("headers"), list) and isinstance(tbl.get("rows"), list) and tbl["rows"]:
                tables.append({"headers": [str(h) for h in tbl["headers"]], "rows": tbl["rows"], "page": pnum})
        tables = verify_tables_against_image(tables)
        table_pers = extract_personal_items_from_tables(tables, validated_fields)
        validated_fields.extend(table_pers)
        if progress_cb:
            progress_cb(1, 1, pnum, validated_fields, tables)
        return {"document_type": raw.get("document_type"), "fields": validated_fields, "tables": tables, "failed_pages": []}

    # Multi-page path: strip repeating boilerplate, process pages in parallel, then merge
    boilerplate = _detect_repeating_boilerplate({p: pages_text.get(p, "") for p in target_pages})
    max_workers = min(MULTIPAGE_LIMITS["PAGE_CONCURRENCY"], len(target_pages))
    timeout_sec = MULTIPAGE_LIMITS["PER_PAGE_TIMEOUT_SEC"]

    page_outputs: Dict[int, Dict[str, Any]] = {}
    failed_pages: List[int] = []
    doc_types_seen: List[str] = []

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        future_map = {
            pool.submit(
                _extract_single_page_unit,
                pnum,
                _strip_boilerplate_from_page(pages_text.get(pnum, ""), boilerplate),
                pages_text.get(pnum, ""),
                stored_path,
                timeout_sec,
            ): pnum
            for pnum in target_pages
        }
        completed = 0
        for fut in as_completed(future_map):
            pnum = future_map[fut]
            completed += 1
            try:
                res = fut.result(timeout=timeout_sec * 2.5)
            except Exception as e:
                res = {"ok": False, "page": pnum, "error": str(e), "fields": [], "tables": []}

            if res.get("ok"):
                page_outputs[pnum] = res
                if res.get("document_type"):
                    doc_types_seen.append(str(res["document_type"]).strip())
                if progress_cb:
                    progress_cb(completed, len(target_pages), pnum, res["fields"], res["tables"])
            else:
                failed_pages.append(pnum)
                if progress_cb:
                    progress_cb(completed, len(target_pages), pnum, [], [])

    merged_fields, merged_tables = _merge_multipage_results(page_outputs, pages_text)
    merged_tables = verify_tables_against_image(merged_tables)
    merged_fields.extend(extract_personal_items_from_tables(merged_tables, merged_fields))
    # Holistic document_type from most common/earliest meaningful page type
    holistic_type = None
    if doc_types_seen:
        counts: Dict[str, int] = {}
        for dt in doc_types_seen:
            counts[dt] = counts.get(dt, 0) + 1
        holistic_type = max(counts.items(), key=lambda kv: kv[1])[0]

    return {
        "document_type": holistic_type,
        "fields": merged_fields,
        "tables": merged_tables,
        "failed_pages": sorted(failed_pages),
    }


_TABLE_NON_PERSONAL_HEADERS = re.compile(
    r"^(?:item|product|description|qty|quantity|unit\s*price|price|amount|total|subtotal|tax|vat|sku|part\s*(?:no|number)|#|sr\.?\s*no)$",
    re.IGNORECASE,
)
_TABLE_PERSON_NAME_HEADERS = re.compile(
    r"\b(?:name|person|patient|employee|member|applicant|customer|client|holder|witness|signatory|contact|dependent|emergency\s*contact)\b",
    re.IGNORECASE,
)
_TABLE_PERSONAL_HEADERS = re.compile(
    r"\b(?:name|person|patient|employee|member|applicant|customer|client|holder|witness|signatory|dependent|emergency|relationship|role|designation|dob|birth|naissance|age|gender|"
    r"ssn|aadhaar|pan|passport|licen[cs]e|national\s*id|voter|tax\s*id|id\s*(?:no|number|#)|patient\s*id|member\s*id|employee\s*id|customer\s*id|badge|"
    r"phone|mobile|cell|tel|telephone|téléphone|email|e-mail|address|adresse|account|iban|card|upi|ifsc|vehicle|salary|diagnosis|prescription|allergy|insurance)\b",
    re.IGNORECASE,
)
_NAME_ROLE_SUFFIX_RE = re.compile(
    r"^(?P<name>[A-Za-z][A-Za-z.\s']{1,60}?)\s*(?:\(|[-–—,]|\brole\s*:\s*)\s*(?P<role>manager|supervisor|director|lead|engineer|technician|doctor|physician|consultant|witness|signatory|representative|agent|spouse|father|mother|guardian|dependent|emergency\s*contact|hr|admin)\)?\s*$",
    re.IGNORECASE,
)


def _split_name_and_role(val: str) -> Tuple[str, Optional[str]]:
    m = _NAME_ROLE_SUFFIX_RE.match((val or "").strip())
    if m:
        return m.group("name").strip(" ,-–—"), m.group("role").strip()
    return (val or "").strip(), None


def _looks_like_person_name(val: str) -> bool:
    v = (val or "").strip()
    if not v or "@" in v:
        return False
    if _PHONE_FMT_RE.match(v) or re.match(r"^[\d\s().+-]+$", v):
        return False
    if re.match(r"^(?:[A-Z]{2,6}[-_]?\d+|\d+[-_][A-Z0-9]+|[A-Z]{5}\d{4}[A-Z])$", v):
        return False
    if not any(ch.isalpha() for ch in v):
        return False
    return True


def extract_personal_items_from_tables(
    tables: List[Dict[str, Any]],
    existing_fields: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Scan every cell of every extracted table for personal information, grouped per row/person and linked by shared IDs."""
    existing_keys = {
        (str(f.get("label") or "").strip().lower(), str(f.get("value") or "").strip().lower())
        for f in (existing_fields or [])
    }
    added: List[Dict[str, Any]] = []

    # Pass 1: Build shared Customer/Employee ID -> Person Name index across all sheets/tables & fields
    id_to_person: Dict[str, str] = {}
    for tbl in tables or []:
        headers = [str(h or "").strip() for h in (tbl.get("headers") or [])]
        for row in (tbl.get("rows") or []):
            if not isinstance(row, dict):
                continue
            r_name = None
            r_ids: List[str] = []
            for h in headers:
                v = _clean_enclosing_punct(str(row.get(h) or "").strip())
                if not v:
                    continue
                hl = h.lower()
                if any(k in hl for k in ("customer id", "employee id", "member id", "client id", "ref", "id")):
                    if not any(k in hl for k in ("email", "upi", "tax", "pan", "aadhaar", "phone")):
                        r_ids.append(re.sub(r"[\s\-]+", "", v.upper()))
                elif _TABLE_PERSON_NAME_HEADERS.search(h) and not any(k in hl for k in ("phone", "mobile", "tel", "email", "address")) and _looks_like_person_name(v):
                    clean_n, _ = _split_name_and_role(v)
                    r_name = r_name or clean_n
            if r_name and r_ids:
                for rid in r_ids:
                    id_to_person.setdefault(rid, r_name)

    for tbl_idx, tbl in enumerate(tables or [], start=1):
        headers = [str(h or "").strip() for h in (tbl.get("headers") or [])]
        rows = tbl.get("rows") or []
        page_num = int(tbl.get("page") or 1)
        sheet_name = tbl.get("sheet") or tbl.get("sheet_name") or f"Sheet {page_num}"
        if not headers or not rows:
            continue

        for r_idx, row in enumerate(rows, start=1):
            if not isinstance(row, dict):
                continue
            # 1) Explicit name column
            row_person_name = None
            row_linked_customer = None
            for h in headers:
                v = _clean_enclosing_punct(str(row.get(h) or "").strip())
                hl = h.lower()
                if (
                    v
                    and _TABLE_PERSON_NAME_HEADERS.search(h)
                    and not any(k in hl for k in ("id", "phone", "mobile", "tel", "email", "address"))
                    and _looks_like_person_name(v)
                ):
                    row_person_name, _ = _split_name_and_role(v)
                    break

            # 2) Fallback: check generic columns (e.g. Col1) or shared Customer/Employee ID
            if not row_person_name:
                for h in headers:
                    v = _clean_enclosing_punct(str(row.get(h) or "").strip())
                    hl = h.lower()
                    if not v:
                        continue
                    if any(k in hl for k in ("customer id", "employee id", "member id", "client id", "ref")):
                        norm_rid = re.sub(r"[\s\-]+", "", v.upper())
                        if norm_rid in id_to_person:
                            row_linked_customer = id_to_person[norm_rid]
                    if not row_person_name and _looks_like_person_name(v) and not _TABLE_NON_PERSONAL_HEADERS.match(h) and len(v.split()) >= 2:
                        row_person_name, _ = _split_name_and_role(v)

            row_personal_cells: List[Tuple[int, str, str]] = []
            for c_idx, h in enumerate(headers, start=1):
                v = _clean_enclosing_punct(str(row.get(h) or "").strip())
                if not v or v.lower() in PLACEHOLDER_VALUES:
                    continue
                if _TABLE_NON_PERSONAL_HEADERS.match(h):
                    continue
                if _TABLE_PERSONAL_HEADERS.search(h) or _EMAIL_RE.match(v) or _looks_like_person_name(v):
                    row_personal_cells.append((c_idx, h, v))

            if not row_personal_cells:
                continue

            resolved_group = row_person_name or row_linked_customer or "Unassigned PII"

            for c_idx, h, v in row_personal_cells:
                for sub in _split_compound_item({"label": h, "value": v, "page": page_num, "confidence": 0.90}):
                    lbl = validate_label_value_consistency(sub["label"], sub["value"])
                    val = sub["value"]
                    k = (lbl.lower(), val.lower())
                    if k in existing_keys:
                        continue
                    existing_keys.add(k)
                    cat = _normalize_category(sub.get("personal_category"), lbl, True)
                    is_sens = _is_sensitive_item(lbl, cat, val)
                    grp = sub.get("person_group")
                    if grp and not _looks_like_person_name(grp):
                        grp = None
                    added.append({
                        "label": lbl,
                        "original_label": h,
                        "added_by_app": bool(sub.get("added_by_app", False)),
                        "type": lbl,
                        "value": val,
                        "section": "Table",
                        "is_personal": True,
                        "personal_category": cat,
                        "person_group": grp or resolved_group,
                        "associated_person": (grp or resolved_group) if (grp or resolved_group) != "Unassigned PII" else None,
                        "linked_customer": row_linked_customer,
                        "source_location": {"page": page_num, "sheet": sheet_name, "row": r_idx, "column": c_idx, "table": tbl_idx},
                        "category": cat or "Identity",
                        "masked_value": mask_personal_value(lbl, cat, val) if is_sens else val,
                        "is_sensitive": is_sens,
                        "page": page_num,
                        "confidence": 0.90,
                        "review": bool(row.get("_needs_check")),
                        "check_reason": "Table row column alignment mismatch" if row.get("_needs_check") else None,
                        "ocr_alternative": None,
                    })
    return added


def verify_tables_against_image(tables: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Flag table rows whose cell count doesn't match header count and attach flat cell list."""
    for tbl in tables or []:
        headers = [str(h or "").strip() for h in (tbl.get("headers") or [])]
        flat_items: List[Dict[str, Any]] = []
        page_num = int(tbl.get("page") or 1)
        mismatched_rows = 0
        for r_idx, row in enumerate(tbl.get("rows") or []):
            if isinstance(row, dict):
                present = sum(1 for h in headers if h in row)
                if present != len(headers):
                    row["_needs_check"] = True
                    mismatched_rows += 1
                row_ctx = str(row.get(headers[0], "")).strip() if headers else ""
                for h in headers:
                    flat_items.append({
                        "label": h,
                        "value": str(row.get(h, "")).strip(),
                        "row_context": row_ctx,
                        "row_index": r_idx,
                        "page": page_num,
                    })
        tbl["flat_items"] = flat_items
        if mismatched_rows > 0:
            tbl["check_reason"] = f"{mismatched_rows} row(s) had missing/mismatched columns vs {len(headers)} headers"
    return tables


def _call_gemini_verify_values(
    personal_items: List[Dict[str, Any]],
    page_images: List[Tuple[int, str, str]],
) -> Optional[List[Dict[str, Any]]]:
    """Re-read personal values directly from page images using Vision (not OCR text)."""
    if not _external_ai_allowed():
        return None
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key or not personal_items or not page_images:
        return None

    targets = [
        {"index": idx, "label": it["label"], "ocr_value": it["value"], "page": it.get("page", 1)}
        for idx, it in enumerate(personal_items)
    ]
    prompt = (
        "Read the attached document image(s) directly and carefully.\n"
        "For each item listed below, transcribe the EXACT characters visible on the page image for that field "
        "(pay close attention to look-alike characters such as 0/O, 1/l/I, 5/S, 8/B, dot vs hyphen, comma vs period).\n"
        "Return strict JSON: {\"verified\": [{\"index\": 0, \"image_value\": \"...\"}]}.\n"
        f"Items to verify:\n{json.dumps(targets)}"
    )
    parts: List[Dict[str, Any]] = [{"text": prompt}]
    for _pnum, mime, b64 in page_images[:4]:
        parts.append({"inline_data": {"mime_type": mime, "data": b64}})

    for model in ("gemini-3.1-flash-lite", "gemini-flash-latest", "gemini-3-flash-preview"):
        try:
            resp = requests.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}",
                json={
                    "contents": [{"parts": parts}],
                    "generationConfig": {"temperature": 0.0, "response_mime_type": "application/json"},
                },
                timeout=15,
            )
            if resp.status_code == 200:
                data = resp.json()
                cands = data.get("candidates") or []
                if cands:
                    txt = cands[0].get("content", {}).get("parts", [{}])[0].get("text", "")
                    parsed = json.loads(txt)
                    if isinstance(parsed, dict) and isinstance(parsed.get("verified"), list):
                        return parsed["verified"]
        except Exception as e:
            logger.debug(f"Gemini verify {model} error: {e}")
    return None


def verify_personal_values_against_image(
    fields: List[Dict[str, Any]],
    stored_path: str = "",
    page_condition: str = "",
) -> List[Dict[str, Any]]:
    """Verify personal values against their exact page images (all pages, batched 4 pages at a time)."""
    personal_indices = [i for i, f in enumerate(fields) if f.get("is_personal")]
    if not personal_indices:
        return fields

    has_quality_warning = bool(
        re.search(r"(?i)\b(?:noisy|low\s*contrast|handwrit|skew|blur|rotat|hard\s*to\s*read|speckl)\b", page_condition or "")
    )
    pages_needed = sorted({int(fields[i].get("page") or 1) for i in personal_indices})
    verified_by_global_idx: Dict[int, str] = {}

    if stored_path:
        # Process pages in batches of 4 so pages 5, 10, 15+ are also verified
        for b_start in range(0, len(pages_needed), 4):
            batch_pages = pages_needed[b_start:b_start + 4]
            page_set = set(batch_pages)
            page_images = _render_page_images_b64(stored_path, page_nums=batch_pages)
            if not page_images:
                continue
            batch_fld_indices = [i for i in personal_indices if int(fields[i].get("page") or 1) in page_set]
            batch_subset = [fields[i] for i in batch_fld_indices]
            verified_list = _call_gemini_verify_values(batch_subset, page_images)
            if verified_list:
                for v in verified_list:
                    if isinstance(v, dict) and isinstance(v.get("index"), int):
                        sub_i = v["index"]
                        if 0 <= sub_i < len(batch_fld_indices):
                            verified_by_global_idx[batch_fld_indices[sub_i]] = str(v.get("image_value") or "").strip()

    for fld_idx in personal_indices:
        fld = fields[fld_idx]
        ocr_val = str(fld.get("value") or "").strip()
        img_val = verified_by_global_idx.get(fld_idx)
        if img_val:
            if img_val != ocr_val:
                fld["value"] = img_val
                fld["ocr_alternative"] = f"OCR read: {ocr_val}"
                fld["review"] = True
                fld["check_reason"] = f"Vision vs OCR mismatch (OCR read: {ocr_val})"
                if fld.get("is_sensitive"):
                    fld["masked_value"] = mask_personal_value(fld["label"], fld.get("personal_category"), img_val)
            elif has_quality_warning:
                is_garb = looks_garbled_text(img_val, fld["label"], fld.get("personal_category"))
                fld["review"] = is_garb
                if is_garb and not fld.get("check_reason"):
                    fld["check_reason"] = "Possible garbled characters on noisy/low-contrast page"
        elif has_quality_warning:
            fld["review"] = True
            if not fld.get("check_reason"):
                fld["check_reason"] = f"Page quality warning ({page_condition or 'low quality'})"

    return fields


def extract_personal_details_for_file(
    fields: List[Dict[str, Any]],
    pages_text: Dict[int, str],
    stored_path: str = "",
) -> List[Dict[str, Any]]:
    """Extract personal details using existing fields, GLiNER + regex hybrid PII detector, and optional AI."""
    items: List[Dict[str, Any]] = []
    seen_keys = set()

    def _add_item(item: Dict[str, Any]) -> None:
        lbl = str(item.get("label") or item.get("type") or "").strip()
        val = str(item.get("value") or "").strip()
        if not lbl or not val:
            return
        k = (lbl.lower(), val.lower())
        if k in seen_keys:
            return
        seen_keys.add(k)
        items.append(item)

    for f in fields or []:
        if f.get("is_personal"):
            _add_item(f)

    if pages_text or fields:
        try:
            from app.core.extraction.pii_extractor import HybridPIIExtractor

            full_text = "\n".join(str(pages_text[p]) for p in sorted(pages_text.keys())) if pages_text else ""
            hybrid_res = HybridPIIExtractor().extract_and_enrich(
                existing_fields=fields or [],
                full_text=full_text,
                ocr_result=None,
                document_id="",
                pages_text=pages_text or None,
            )
            for p_item in hybrid_res.get("personal_fields", []) or []:
                lbl = str(p_item.get("label") or "").strip()
                val = str(p_item.get("value") or "").strip()
                cat = _normalize_category(p_item.get("personal_category") or p_item.get("category"), lbl, True) or "Other"
                if NON_PERSONAL_LABEL_PATTERNS.match(lbl):
                    continue
                _add_item(
                    {
                        **p_item,
                        "label": lbl,
                        "value": val,
                        "category": cat,
                        "personal_category": cat,
                        "is_personal": True,
                        "is_sensitive": True,
                        "masked_value": mask_personal_value(lbl, cat, val),
                    }
                )
        except Exception as h_err:
            logger.debug(f"HybridPIIExtractor skipped: {h_err}")

    if not items and _external_ai_allowed():
        res = extract_all_fields_single_pass(pages_text, stored_path)
        for f in res.get("fields", []):
            if f.get("is_personal"):
                _add_item(f)

    return items


def merge_personal_items_with_overrides(
    ai_items: List[Dict[str, Any]],
    extracted_fields: List[Dict[str, Any]],
    overrides: List[Any],
) -> Tuple[List[Dict[str, Any]], set]:
    """Merge single-pass personal items with persisted user overrides (never overwriting user edits)."""
    unmarked_keys = set()
    marked_overrides: Dict[Tuple[str, str], Any] = {}
    added_overrides: List[Any] = []

    for ov in overrides or []:
        lbl = str(getattr(ov, "label", "") or "").strip()
        val = str(getattr(ov, "value", "") or "").strip()
        act = str(getattr(ov, "action", "") or "").strip()
        key = (lbl.lower(), val.lower())
        if act == "unmark_personal":
            unmarked_keys.add(key)
        elif act == "mark_personal":
            marked_overrides[key] = ov
        elif act == "add":
            added_overrides.append(ov)

    fld_lookup: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for fld in extracted_fields or []:
        fl = str(fld.get("label") or "").strip()
        fv = str(fld.get("value") or "").strip()
        if fl and fv:
            fld_lookup[(fl.lower(), fv.lower())] = fld

    merged_by_key: Dict[Tuple[str, str], Dict[str, Any]] = {}

    for it in ai_items or []:
        lbl = str(it.get("label") or it.get("type") or "").strip()
        val = str(it.get("value") or "").strip()
        if not lbl or not val:
            continue
        k = (lbl.lower(), val.lower())
        if k in unmarked_keys:
            continue
        cat = _normalize_category(it.get("personal_category") or it.get("category"), lbl, True)
        is_sens = _is_sensitive_item(lbl, cat, val)
        merged_by_key[k] = {
            **it,
            "label": lbl,
            "type": lbl,
            "value": val,
            "masked_value": mask_personal_value(lbl, cat, val) if is_sens else val,
            "is_sensitive": is_sens,
            "category": cat,
            "personal_category": cat,
            "is_personal": True,
            "added_by_user": False,
            "override_id": None,
        }

    for k, ov in marked_overrides.items():
        if k in unmarked_keys or k in merged_by_key:
            continue
        lbl = str(ov.label).strip()
        val = str(ov.value).strip()
        cat = _normalize_category(getattr(ov, "category", None), lbl, True)
        src_fld = fld_lookup.get(k, {})
        page_num = int(src_fld.get("page") or 1)
        conf = float(src_fld.get("confidence") or 1.0)
        is_sens = _is_sensitive_item(lbl, cat, val)
        merged_by_key[k] = {
            "id": ov.id,
            "override_id": ov.id,
            "label": lbl,
            "type": lbl,
            "value": val,
            "masked_value": mask_personal_value(lbl, cat, val) if is_sens else val,
            "is_sensitive": is_sens,
            "category": cat,
            "personal_category": cat,
            "page": page_num,
            "confidence": round(conf, 2),
            "review": False,
            "is_personal": True,
            "added_by_user": False,
        }

    for ov in added_overrides:
        lbl = str(ov.label).strip()
        val = str(ov.value).strip()
        if not lbl or not val:
            continue
        k = (lbl.lower(), val.lower())
        if k in unmarked_keys:
            continue
        if k in merged_by_key:
            merged_by_key[k]["is_personal"] = True
            continue
        cat = _normalize_category(getattr(ov, "category", None), lbl, True)
        is_sens = _is_sensitive_item(lbl, cat, val)
        merged_by_key[k] = {
            "id": ov.id,
            "override_id": ov.id,
            "label": lbl,
            "type": lbl,
            "value": val,
            "masked_value": mask_personal_value(lbl, cat, val) if is_sens else val,
            "is_sensitive": is_sens,
            "category": cat,
            "personal_category": cat,
            "page": 1,
            "confidence": 1.0,
            "review": False,
            "is_personal": True,
            "added_by_user": True,
        }

    return list(merged_by_key.values()), set(merged_by_key.keys())
