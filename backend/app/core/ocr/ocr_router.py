"""Quality-gated English-only multi-engine OCR router."""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

import numpy as np

from app.core.interfaces import OCRResult
from app.core.ocr.ocr_comparator import compare_ocr_results
from app.core.ocr.ocr_quality import evaluate_ocr_quality
from app.core.settings import get_app_settings

logger = logging.getLogger("core.ocr.router")


class IntelligentOCRRouter:
    """Routes low-quality primary OCR outputs to English TrOCR selectively."""

    def enhance_if_needed(
        self,
        primary_result: OCRResult,
        page_images: Optional[Dict[int, np.ndarray]] = None,
        is_handwritten_hint: bool = False,
        expected_pages: Optional[int] = None,
    ) -> Dict[str, Any]:
        settings = get_app_settings()
        exp_pages = expected_pages or max(1, primary_result.pages_count or (len(page_images) if page_images else 1))
        primary_quality = evaluate_ocr_quality(primary_result, expected_pages=exp_pages)

        provider_outputs: Dict[str, Dict[str, Any]] = {
            primary_result.engine_name: {
                "engine_name": primary_result.engine_name,
                "full_text": primary_result.full_text,
                "quality": primary_quality,
            }
        }

        if (not primary_quality["needs_fallback"] and not is_handwritten_hint) or not settings.OCR_FALLBACK_ENABLED or not page_images:
            return {
                "selected": primary_result,
                "ocr_provider": primary_result.engine_name,
                "fallback_triggered": False,
                "primary_quality": primary_quality,
                "comparisons": [primary_quality],
                "provider_outputs": provider_outputs,
            }

        candidates: List[OCRResult] = [primary_result]

        if settings.HF_OCR_ENABLED and (settings.HF_TROCR_ENABLED or is_handwritten_hint):
            model_id = "unknown"
            try:
                from app.core.ocr.trocr_provider import TrOCRProvider

                model_id = (
                    settings.HF_TROCR_HANDWRITTEN_MODEL
                    if (is_handwritten_hint or primary_quality["avg_confidence"] < 0.55)
                    else settings.HF_TROCR_MODEL
                )
                logger.info(
                    f"OCR quality low (score={primary_quality['quality_score']}, reasons={primary_quality['reasons']}); "
                    f"invoking TrOCR fallback model={model_id}"
                )
                trocr_res = TrOCRProvider.get_singleton(key=f"trocr:{model_id}", model_id=model_id).recognize_page_images(
                    page_images
                )
                if trocr_res.full_text.strip():
                    candidates.append(trocr_res)
                    provider_outputs[trocr_res.engine_name] = {
                        "engine_name": trocr_res.engine_name,
                        "full_text": trocr_res.full_text,
                        "quality": evaluate_ocr_quality(trocr_res, expected_pages=exp_pages),
                    }
            except Exception as exc:
                logger.warning(f"TrOCR fallback failed for model={model_id}: {exc}", exc_info=True)

        if len(candidates) == 1:
            return {
                "selected": primary_result,
                "ocr_provider": primary_result.engine_name,
                "fallback_triggered": False,
                "primary_quality": primary_quality,
                "comparisons": [primary_quality],
                "provider_outputs": provider_outputs,
            }

        compared = compare_ocr_results(candidates, expected_pages=exp_pages)
        selected = compared["selected"]
        fallback_triggered = selected.engine_name != primary_result.engine_name
        logger.info(
            f"OCR router decision: selected_engine={selected.engine_name} "
            f"fallback_triggered={fallback_triggered} candidates={[c.engine_name for c in candidates]}"
        )
        return {
            "selected": selected,
            "ocr_provider": selected.engine_name,
            "fallback_triggered": fallback_triggered,
            "primary_quality": primary_quality,
            "comparisons": compared["comparisons"],
            "provider_outputs": provider_outputs,
        }


_router_singleton: Optional[IntelligentOCRRouter] = None


def get_ocr_router() -> IntelligentOCRRouter:
    global _router_singleton
    if _router_singleton is None:
        _router_singleton = IntelligentOCRRouter()
    return _router_singleton
