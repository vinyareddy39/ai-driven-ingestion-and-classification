"""OCR extraction quality evaluation for routing and fallback decisions."""

from __future__ import annotations

import re
from typing import Any, Dict, List

from app.core.interfaces import OCRResult
from app.core.settings import get_app_settings

_GARBAGE_CHARS_RE = re.compile(r"[\ufffd\x00-\x08\x0b\x0c\x0e-\x1f~`|\\^]")


def evaluate_ocr_quality(ocr_result: OCRResult, expected_pages: int = 1) -> Dict[str, Any]:
    """Score an OCRResult across confidence, readability, completeness, and page coverage."""
    settings = get_app_settings()
    threshold = float(getattr(settings, "OCR_CONFIDENCE_THRESHOLD", 0.78) or 0.78)

    text = (ocr_result.full_text or "").strip()
    text_length = len(text)
    tokens = [t for t in text.split() if t]
    word_count = len(tokens)

    boxes = ocr_result.bounding_boxes or []
    if boxes:
        avg_confidence = sum(float(getattr(b, "confidence", 0.0) or 0.0) for b in boxes) / len(boxes)
        pages_covered = len({int(getattr(b, "page", 1) or 1) for b in boxes if (getattr(b, "text", "") or "").strip()})
    else:
        avg_confidence = 1.0 if ("digital" in (ocr_result.engine_name or "").lower() and text_length > 0) else (0.5 if text_length > 0 else 0.0)
        pages_covered = 1 if text_length > 0 else 0

    non_ws = [c for c in text if not c.isspace()]
    if non_ws:
        alnum_count = sum(1 for c in non_ws if c.isalnum())
        alnum_ratio = alnum_count / len(non_ws)
        garbage_count = len(_GARBAGE_CHARS_RE.findall(text))
        garbage_ratio = garbage_count / len(non_ws)
    else:
        alnum_ratio = 0.0
        garbage_ratio = 1.0

    short_junk = sum(1 for t in tokens if len(t) == 1 and not t.isalnum())
    short_junk_ratio = (short_junk / word_count) if word_count else 1.0

    page_coverage = min(1.0, pages_covered / max(1, expected_pages))
    completeness = min(1.0, word_count / 12.0)

    quality_score = (
        0.40 * avg_confidence
        + 0.25 * alnum_ratio
        + 0.20 * completeness
        + 0.15 * page_coverage
        - 0.35 * garbage_ratio
        - 0.15 * short_junk_ratio
    )
    quality_score = round(max(0.0, min(1.0, quality_score)), 4)

    reasons: List[str] = []
    if text_length < 15 or word_count < 3:
        reasons.append("empty_or_sparse_text")
    if avg_confidence < threshold:
        reasons.append("low_confidence")
    if quality_score < threshold:
        reasons.append("low_quality_score")
    if garbage_ratio > 0.25:
        reasons.append("high_garbage_ratio")
    if alnum_ratio < 0.45 and text_length > 0:
        reasons.append("low_alnum_ratio")
    if expected_pages > 1 and page_coverage < 1.0:
        reasons.append("incomplete_pages")

    return {
        "engine_name": ocr_result.engine_name,
        "text_length": text_length,
        "word_count": word_count,
        "avg_confidence": round(avg_confidence, 4),
        "alnum_ratio": round(alnum_ratio, 4),
        "garbage_ratio": round(garbage_ratio, 4),
        "page_coverage": round(page_coverage, 4),
        "quality_score": quality_score,
        "threshold": threshold,
        "needs_fallback": len(reasons) > 0,
        "reasons": reasons,
    }
