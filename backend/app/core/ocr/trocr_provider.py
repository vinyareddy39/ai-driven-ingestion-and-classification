"""English TrOCR fallback provider for degraded scans and handwritten text crops."""

from __future__ import annotations

import io
import logging
import os
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np
from PIL import Image

from app.core.interfaces import BoundingBox, OCRResult
from app.core.ocr.huggingface_provider import (
    HuggingFaceProviderBase,
    has_sufficient_disk_space,
    is_hf_offline,
)
from app.core.preprocessing import preprocess_image
from app.core.settings import get_app_settings

logger = logging.getLogger("core.ocr.trocr")


def detect_line_crops(img_bgr: np.ndarray) -> List[Tuple[int, int, int, int]]:
    """Detect text-line bounding boxes (x, y, w, h) before passing crops to TrOCR."""
    gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY) if len(img_bgr.shape) == 3 else img_bgr
    _, bw = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (25, 3))
    dilated = cv2.dilate(bw, kernel, iterations=1)
    contours, _ = cv2.findContours(dilated, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    h, _ = gray.shape[:2]
    boxes: List[Tuple[int, int, int, int]] = []
    for c in contours:
        x, y, cw, ch = cv2.boundingRect(c)
        if cw >= 20 and 8 <= ch <= int(h * 0.40):
            boxes.append((x, y, cw, ch))
    boxes.sort(key=lambda b: (b[1], b[0]))
    return boxes


class TrOCRProvider(HuggingFaceProviderBase):
    """Lazy-loaded English TrOCR provider (printed and handwritten)."""

    PRINTED_MODEL = "microsoft/trocr-base-printed"
    HANDWRITTEN_MODEL = "microsoft/trocr-base-handwritten"

    def __init__(self, model_id: str = PRINTED_MODEL, **kwargs: Any):
        super().__init__(model_id=model_id, **kwargs)

    def _ensure_loaded(self) -> bool:
        if self._model is not None and self._processor is not None:
            return True
        with self._load_lock:
            if self._model is not None and self._processor is not None:
                return True
            try:
                from transformers import TrOCRProcessor, VisionEncoderDecoderModel

                logger.info(f"Loading TrOCR model={self.model_id} device={self.device} cache_dir={self.cache_dir}")
                loaded = False
                for cdir in (self.cache_dir, None):
                    try:
                        kw = self._from_pretrained_kwargs(local_only=True, cache_dir=cdir)
                        if cdir is None:
                            kw.pop("cache_dir", None)
                        self._processor = TrOCRProcessor.from_pretrained(self.model_id, **kw)
                        self._model = VisionEncoderDecoderModel.from_pretrained(self.model_id, **kw)
                        loaded = True
                        break
                    except Exception:
                        continue

                if not loaded:
                    if is_hf_offline() or not has_sufficient_disk_space(self.cache_dir, min_gb=1.5):
                        raise RuntimeError(f"TrOCR weights for {self.model_id} unavailable offline or low disk.")
                    kw_net = self._from_pretrained_kwargs(local_only=False)
                    self._processor = TrOCRProcessor.from_pretrained(self.model_id, **kw_net)
                    self._model = VisionEncoderDecoderModel.from_pretrained(self.model_id, **kw_net)

                self._model.eval()
                if self.device == "cuda":
                    self._model.to("cuda")
                    self._model.half()
                logger.info(f"TrOCR loaded successfully: model={self.model_id} device={self.device}")
                return True
            except Exception as exc:
                self._load_error = str(exc)
                logger.warning(f"TrOCR load failed for model={self.model_id}: {exc}")
                return False

    def recognize_page_images(
        self,
        pages: Dict[int, np.ndarray],
        batch_size: Optional[int] = None,
    ) -> OCRResult:
        """Preprocess pages, crop text lines, run batched TrOCR inference (or HF Inference API), and preserve bounding boxes."""
        settings = get_app_settings()
        bs = batch_size or settings.OCR_BATCH_SIZE or 8
        if not settings.HF_OCR_ENABLED or not settings.HF_TROCR_ENABLED:
            return OCRResult(
                full_text="",
                pages_count=len(pages),
                bounding_boxes=[],
                engine_name=f"trocr:{self.model_id}",
                engine_version="unavailable",
                page_methods=[],
            )
        if not self._ensure_loaded():
            from app.core.privacy import is_external_ai_allowed

            hf_token = (os.getenv("HF_TOKEN") or os.getenv("HUGGINGFACEHUB_API_TOKEN") or "").strip()
            if hf_token and is_external_ai_allowed():
                return self._recognize_via_inference_api(pages, hf_token)
            return OCRResult(
                full_text="",
                pages_count=len(pages),
                bounding_boxes=[],
                engine_name=f"trocr:{self.model_id}",
                engine_version="unavailable",
                page_methods=[],
            )

        import torch

        all_lines: List[str] = []
        bboxes: List[BoundingBox] = []
        page_methods: List[str] = []

        for p_num in sorted(pages.keys()):
            raw_img = pages[p_num]
            prep_img, _ = preprocess_image(raw_img)
            boxes = detect_line_crops(prep_img)
            if not boxes:
                h, w = prep_img.shape[:2]
                boxes = [(0, 0, w, h)]

            crops: List[Image.Image] = []
            for x, y, cw, ch in boxes:
                crop_bgr = prep_img[y : y + ch, x : x + cw]
                crop_rgb = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2RGB)
                crops.append(Image.fromarray(crop_rgb))

            texts: List[str] = []
            for i in range(0, len(crops), bs):
                batch_imgs = crops[i : i + bs]
                pv = self._processor(batch_imgs, return_tensors="pt").pixel_values.to(self.device)
                if self.device == "cuda":
                    pv = pv.half()
                with torch.inference_mode():
                    gen_ids = self._model.generate(pv, max_new_tokens=48, num_beams=1)
                texts.extend(self._processor.batch_decode(gen_ids, skip_special_tokens=True))

            for (x, y, cw, ch), txt in zip(boxes, texts):
                clean_t = (txt or "").strip()
                if not clean_t:
                    continue
                all_lines.append(clean_t)
                bboxes.append(
                    BoundingBox(
                        text=clean_t,
                        x0=float(x),
                        y0=float(y),
                        x1=float(x + cw),
                        y1=float(y + ch),
                        page=p_num,
                        confidence=0.88,
                    )
                )
            page_methods.append(f"trocr:{self.model_id.split('/')[-1]}")

        full_text = "\n".join(all_lines)
        logger.info(f"TrOCR inference complete: model={self.model_id} pages={len(pages)} crops={len(bboxes)} chars={len(full_text)}")
        return OCRResult(
            full_text=full_text,
            pages_count=len(pages),
            bounding_boxes=bboxes,
            engine_name=f"trocr:{self.model_id}",
            engine_version="1.0.0",
            page_methods=page_methods,
        )

    def _recognize_via_inference_api(self, pages: Dict[int, np.ndarray], hf_token: str) -> OCRResult:
        """Call Hugging Face Inference API for TrOCR when local PyTorch/Transformers are not installed."""
        import httpx

        urls = [
            f"https://router.huggingface.co/hf-inference/models/{self.model_id}",
            f"https://api-inference.huggingface.co/models/{self.model_id}",
        ]
        headers = {
            "Authorization": f"Bearer {hf_token}",
            "Content-Type": "image/png",
            "x-wait-for-model": "true",
        }
        all_lines: List[str] = []
        bboxes: List[BoundingBox] = []
        page_methods: List[str] = []

        with httpx.Client(timeout=30.0) as client:
            for p_num in sorted(pages.keys()):
                raw_img = pages[p_num]
                prep_img, _ = preprocess_image(raw_img)
                boxes = detect_line_crops(prep_img)[:40]
                if not boxes:
                    h, w = prep_img.shape[:2]
                    boxes = [(0, 0, w, h)]

                for x, y, cw, ch in boxes:
                    crop_bgr = prep_img[y : y + ch, x : x + cw]
                    crop_rgb = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2RGB)
                    buf = io.BytesIO()
                    Image.fromarray(crop_rgb).save(buf, format="PNG")
                    img_bytes = buf.getvalue()

                    txt = ""
                    for url in urls:
                        try:
                            resp = client.post(url, headers=headers, content=img_bytes)
                            if resp.status_code in (404, 410):
                                continue
                            if resp.status_code == 200:
                                payload = resp.json()
                                if isinstance(payload, list) and payload:
                                    txt = str(payload[0].get("generated_text") or "").strip()
                                elif isinstance(payload, dict):
                                    txt = str(payload.get("generated_text") or "").strip()
                            else:
                                logger.warning(f"HF Inference API status={resp.status_code} model={self.model_id}")
                            break
                        except Exception as api_err:
                            logger.warning(f"HF Inference API error for {self.model_id}: {api_err}")
                            break

                    if txt:
                        all_lines.append(txt)
                        bboxes.append(
                            BoundingBox(
                                text=txt,
                                x0=float(x),
                                y0=float(y),
                                x1=float(x + cw),
                                y1=float(y + ch),
                                page=p_num,
                                confidence=0.85,
                            )
                        )
                page_methods.append(f"trocr_api:{self.model_id.split('/')[-1]}")

        full_text = "\n".join(all_lines)
        logger.info(f"HF Inference API TrOCR complete: model={self.model_id} crops={len(bboxes)} chars={len(full_text)}")
        return OCRResult(
            full_text=full_text,
            pages_count=len(pages),
            bounding_boxes=bboxes,
            engine_name=f"trocr_api:{self.model_id}",
            engine_version="hf-inference-api",
            page_methods=page_methods,
        )
