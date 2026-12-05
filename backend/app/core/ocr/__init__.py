"""English-only quality-gated multi-engine OCR package."""

from app.core.ocr.huggingface_provider import HuggingFaceProviderBase, model_in_cache, resolve_hf_device
from app.core.ocr.ocr_quality import evaluate_ocr_quality
from app.core.ocr.ocr_comparator import compare_ocr_results
from app.core.ocr.ocr_router import IntelligentOCRRouter, get_ocr_router

__all__ = [
    "HuggingFaceProviderBase",
    "model_in_cache",
    "resolve_hf_device",
    "evaluate_ocr_quality",
    "compare_ocr_results",
    "IntelligentOCRRouter",
    "get_ocr_router",
]
