"""Regex and checksum validation for extracted personal and structured entities."""

from __future__ import annotations

import re
from typing import Any, Dict

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")
_PHONE_RE = re.compile(r"^\+?[\d\s().\-]{7,20}$")
_PAN_RE = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]$")
_SSN_RE = re.compile(r"^(?!000|666|9\d{2})\d{3}[- ]?(?!00)\d{2}[- ]?(?!0000)\d{4}$")
_DATE_RE = re.compile(
    r"^(?:\d{1,4}[/\-.]\d{1,2}[/\-.]\d{1,4}|\d{1,2}\s+[A-Za-z]{3,9}\s+\d{2,4}|[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{2,4})$"
)

_VERHOEFF_D = [
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
    [1, 2, 3, 4, 0, 6, 7, 8, 9, 5],
    [2, 3, 4, 0, 1, 7, 8, 9, 5, 6],
    [3, 4, 0, 1, 2, 8, 9, 5, 6, 7],
    [4, 0, 1, 2, 3, 9, 5, 6, 7, 8],
    [5, 9, 8, 7, 6, 0, 4, 3, 2, 1],
    [6, 5, 9, 8, 7, 1, 0, 4, 3, 2],
    [7, 6, 5, 9, 8, 2, 1, 0, 4, 3],
    [8, 7, 6, 5, 9, 3, 2, 1, 0, 4],
    [9, 8, 7, 6, 5, 4, 3, 2, 1, 0],
]
_VERHOEFF_P = [
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
    [1, 5, 7, 6, 2, 8, 3, 0, 9, 4],
    [5, 8, 0, 3, 7, 9, 6, 1, 4, 2],
    [8, 9, 1, 6, 0, 4, 3, 5, 2, 7],
    [9, 4, 5, 3, 1, 2, 6, 8, 7, 0],
    [4, 2, 8, 6, 5, 7, 3, 9, 0, 1],
    [2, 7, 9, 3, 8, 0, 6, 4, 1, 5],
    [7, 0, 4, 6, 9, 1, 3, 2, 5, 8],
]


def validate_verhoeff(number: str) -> bool:
    digits = re.sub(r"\D", "", number or "")
    if len(digits) != 12 or digits[0] in ("0", "1"):
        return False
    c = 0
    for i, item in enumerate(reversed(digits)):
        c = _VERHOEFF_D[c][_VERHOEFF_P[i % 8][int(item)]]
    return c == 0


def validate_luhn(number: str) -> bool:
    digits = re.sub(r"\D", "", number or "")
    if not (13 <= len(digits) <= 19):
        return False
    total = 0
    for idx, ch in enumerate(reversed(digits)):
        n = int(ch)
        if idx % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def validate_iban(value: str) -> bool:
    cleaned = re.sub(r"\s+", "", (value or "").upper())
    if not re.match(r"^[A-Z]{2}\d{2}[A-Z0-9]{11,30}$", cleaned):
        return False
    rearranged = cleaned[4:] + cleaned[:4]
    numeric = "".join(str(ord(ch) - 55) if ch.isalpha() else ch for ch in rearranged)
    return int(numeric) % 97 == 1


def validate_extracted_entity(category: str, label: str, value: str) -> Dict[str, Any]:
    val = (value or "").strip()
    lbl = (label or "").lower()
    cat = (category or "").strip()
    if not val:
        return {"validation_status": "empty", "validator": "none"}
    if "email" in lbl or ("@" in val and "." in val):
        return {"validation_status": "valid" if _EMAIL_RE.match(val) else "format_warning", "validator": "email_regex"}
    if any(k in lbl for k in ("phone", "mobile", "tel", "contact")) and cat == "Contact":
        digits = re.sub(r"\D", "", val)
        ok = bool(_PHONE_RE.match(val)) and 7 <= len(digits) <= 15
        return {"validation_status": "valid" if ok else "format_warning", "validator": "phone_digits"}
    if "aadhaar" in lbl:
        return {"validation_status": "valid" if validate_verhoeff(val) else "format_warning", "validator": "aadhaar_verhoeff"}
    if "pan" in lbl and "company" not in lbl:
        return {"validation_status": "valid" if _PAN_RE.match(val.upper()) else "format_warning", "validator": "pan_regex"}
    if "ssn" in lbl or "social security" in lbl:
        return {"validation_status": "valid" if _SSN_RE.match(val) else "format_warning", "validator": "ssn_regex"}
    if "iban" in lbl:
        return {"validation_status": "valid" if validate_iban(val) else "format_warning", "validator": "iban_mod97"}
    if "card" in lbl and any(c.isdigit() for c in val):
        return {"validation_status": "valid" if validate_luhn(val) else "format_warning", "validator": "luhn"}
    if any(k in lbl for k in ("birth", "dob", "date")):
        return {"validation_status": "valid" if _DATE_RE.match(val) else "format_warning", "validator": "date_regex"}
    return {"validation_status": "unverified", "validator": "heuristic"}
