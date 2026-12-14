"""Fast English PaddleOCR primary OCR provider with thread-safe singleton reuse and LRU caching."""

from __future__ import annotations

from collections import OrderedDict
import hashlib
import logging
import os
import threading
from typing import Any, Dict, List, Optional

import numpy as np

from app.core.interfaces import BoundingBox, OCRResult
from app.core.ocr.huggingface_provider import resolve_hf_device
from app.core.settings import get_app_settings

logger = logging.getLogger("core.ocr.paddle")


class PaddleOCRProvider:
    """Thread-safe lazy singleton wrapping PaddleOCR (lang='en') for fast scanned-page OCR."""

    _instances: Dict[str, "PaddleOCRProvider"] = {}
    _registry_lock = threading.Lock()

    def __init__(self, lang: str = "en"):
        self.lang = lang
        self.device = resolve_hf_device()
        self._engine: Any = None
        self._load_lock = threading.Lock()
        self._infer_lock = threading.Lock()
        self._load_error: Optional[str] = None
        self._page_cache: "OrderedDict[str, tuple[str, List[BoundingBox]]]" = OrderedDict()

    @classmethod
    def get_singleton(cls, lang: str = "en") -> "PaddleOCRProvider":
        with cls._registry_lock:
            if lang not in cls._instances:
                cls._instances[lang] = cls(lang=lang)
            return cls._instances[lang]

    def is_loaded(self) -> bool:
        return self._engine is not None

    def unload(self) -> None:
        """Release PaddleOCR engine and page cache under memory pressure."""
        with self._load_lock:
            self._engine = None
            self._page_cache.clear()
        import gc
        gc.collect()

    def _ensure_loaded(self) -> bool:
        if self._engine is not None:
            return True
        with self._load_lock:
            if self._engine is not None:
                return True
            # Prefer RapidOCR (ONNX Runtime PP-OCR) on CPU for 8-12x faster inference and lower RAM
            if self.lang == "en":
                try:
                    from rapidocr_onnxruntime import RapidOCR
                    self._engine = RapidOCR()
                    self._is_rapidocr = True
                    logger.info("RapidOCR (ONNX PP-OCR) loaded successfully for lang=en")
                    return True
                except Exception as rex:
                    logger.debug(f"RapidOCR unavailable, falling back to PaddleOCR: {rex}")
            self._is_rapidocr = False
            try:
                os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")
                os.environ.setdefault("FLAGS_use_mkldnn", "0")
                try:
                    import torch  # noqa: F401 - load torch before paddle DLLs on Windows
                except Exception:
                    pass
                from paddleocr import PaddleOCR

                cfg_threads = int(getattr(get_app_settings(), "OCR_CPU_THREADS", 0) or 0)
                cpu_threads = cfg_threads if cfg_threads > 0 else min(8, max(1, os.cpu_count() or 2))
                logger.info(f"Loading PaddleOCR lang={self.lang} (English PP-OCRv5_mobile det+rec, cpu_threads={cpu_threads})")
                try:
                    self._engine = PaddleOCR(
                        lang=self.lang,
                        cpu_threads=cpu_threads,
                        text_detection_model_name="PP-OCRv5_mobile_det",
                        text_recognition_model_name="en_PP-OCRv5_mobile_rec",
                        use_doc_orientation_classify=False,
                        use_doc_unwarping=False,
                        use_textline_orientation=False,
                        enable_mkldnn=False,
                    )
                except Exception:
                    self._engine = PaddleOCR(
                        lang=self.lang,
                        cpu_threads=cpu_threads,
                        use_doc_orientation_classify=False,
                        use_doc_unwarping=False,
                        use_textline_orientation=False,
                        enable_mkldnn=False,
                    )
                logger.info(f"PaddleOCR loaded successfully: lang={self.lang}")
                return True
            except Exception as exc:
                self._load_error = str(exc)
                logger.warning(f"PaddleOCR unavailable (lang={self.lang}): {exc}")
                return False

    def recognize_page_images(self, pages: Dict[int, np.ndarray]) -> OCRResult:
        settings = get_app_settings()
        if not getattr(settings, "OCR_PADDLE_ENABLED", True) or not self._ensure_loaded():
            return OCRResult(
                full_text="",
                pages_count=len(pages),
                bounding_boxes=[],
                engine_name=f"paddleocr:{self.lang}",
                engine_version="unavailable",
                page_methods=[],
            )

        all_lines: List[str] = []
        bboxes: List[BoundingBox] = []
        page_methods: List[str] = []

        for p_num in sorted(pages.keys()):
            img = pages[p_num]
            img_hash = hashlib.sha256(img.tobytes()).hexdigest()
            cached = self._page_cache.get(img_hash)
            if cached is not None:
                c_text, c_boxes = cached
                if c_text:
                    all_lines.append(c_text)
                for b in c_boxes:
                    bboxes.append(BoundingBox(text=b.text, x0=b.x0, y0=b.y0, x1=b.x1, y1=b.y1, page=p_num, confidence=b.confidence))
                page_methods.append(f"paddleocr:{self.lang}:cached")
                continue

            try:
                with self._infer_lock:
                    if getattr(self, "_is_rapidocr", False):
                        raw_res, _ = self._engine(img)
                        res_list = [{
                            "rec_texts": [r[1] for r in (raw_res or [])],
                            "rec_scores": [float(r[2]) for r in (raw_res or [])],
                            "dt_polys": [r[0] for r in (raw_res or [])],
                        }]
                    else:
                        res_list = self._engine.predict(img)
            except Exception as exc:
                logger.warning(f"PaddleOCR predict failed on page {p_num}: {exc}")
                continue

            page_lines: List[str] = []
            page_boxes: List[BoundingBox] = []
            for item in res_list or []:
                texts = item.get("rec_texts") if hasattr(item, "get") else []
                scores = item.get("rec_scores") if hasattr(item, "get") else []
                polys = item.get("dt_polys") if hasattr(item, "get") else []

                for idx, txt in enumerate(texts or []):
                    clean_t = str(txt or "").strip()
                    if not clean_t:
                        continue
                    conf = float(scores[idx]) if idx < len(scores or []) else 0.90
                    poly = polys[idx] if idx < len(polys or []) else None
                    if poly is not None and len(poly) >= 4:
                        xs = [float(pt[0]) for pt in poly]
                        ys = [float(pt[1]) for pt in poly]
                        x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
                    else:
                        h, w = img.shape[:2]
                        x0, y0, x1, y1 = 0.0, 0.0, float(w), float(h)
                    page_lines.append(clean_t)
                    page_boxes.append(
                        BoundingBox(text=clean_t, x0=x0, y0=y0, x1=x1, y1=y1, page=p_num, confidence=round(conf, 4))
                    )

            page_text = "\n".join(page_lines)
            self._page_cache[img_hash] = (page_text, page_boxes)
            if len(self._page_cache) > 256:
                self._page_cache.popitem(last=False)

            all_lines.extend(page_lines)
            bboxes.extend(page_boxes)
            page_methods.append(f"paddleocr:{self.lang}")

        full_text = "\n".join(all_lines)
        logger.info(f"PaddleOCR inference complete: lang={self.lang} pages={len(pages)} lines={len(bboxes)} chars={len(full_text)}")
        return OCRResult(
            full_text=full_text,
            pages_count=len(pages),
            bounding_boxes=bboxes,
            engine_name=f"paddleocr:{self.lang}",
            engine_version="3.x",
            page_methods=page_methods,
        )
