"""Compare candidate OCR outputs using readability, completeness, and structure rather than confidence alone."""

from __future__ import annotations

import re
from typing import Any, Dict, List

from app.core.interfaces import OCRResult
from app.core.ocr.ocr_quality import evaluate_ocr_quality

_STRUCTURED_SIGNAL_RE = re.compile(r"(?:\b\d{2,}\b|[:/@\-])")


def compare_ocr_results(candidates: List[OCRResult], expected_pages: int = 1) -> Dict[str, Any]:
    if not candidates:
        raise ValueError("compare_ocr_results requires at least one OCRResult candidate")

    scored: List[Dict[str, Any]] = []
    max_words = max(1, max(len((c.full_text or "").split()) for c in candidates))

    for cand in candidates:
        q = evaluate_ocr_quality(cand, expected_pages=expected_pages)
        words = q["word_count"]
        word_norm = min(1.0, words / max_words) if words > 0 else 0.0
        signals = len(_STRUCTURED_SIGNAL_RE.findall(cand.full_text or ""))
        signal_score = min(1.0, signals / 10.0)

        composite = (
            0.45 * q["quality_score"]
            + 0.30 * word_norm
            + 0.15 * q["alnum_ratio"]
            + 0.10 * signal_score
        )
        if q["text_length"] == 0:
            composite = 0.0

        scored.append({"result": cand, "engine_name": cand.engine_name, "composite_score": round(composite, 4), "quality": q})

    scored.sort(key=lambda item: (item["composite_score"], item["quality"]["text_length"]), reverse=True)
    winner = scored[0]
    return {
        "selected": winner["result"],
        "selected_engine": winner["engine_name"],
        "comparisons": [{"engine_name": s["engine_name"], "composite_score": s["composite_score"], **s["quality"]} for s in scored],
    }
