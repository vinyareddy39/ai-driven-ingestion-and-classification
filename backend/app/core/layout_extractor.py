"""Generalized Layout-Aware Field and Table Extraction Engine.

1. Universal Document Reading: digital PDFs read via native text layer (dict with positions and font sizes);
   scanned images and image-only PDFs preprocessed (orientation, skew, noise) and OCR'd into the EXACT same layout block structures.
2. Layout blocks per page: position, size, style, reading order, and block roles (headline, paragraph, list, table, form_row, footer, decoration).
3. Candidate details: meaningful business units, avoiding decoration, fine print, and footer noise.
4. Table filtering: structured tables extracted only when primary document focus.
5. Found vs Generated labels: layout-aware found labels ('document') vs context-based generated labels ('generated') with alternatives.
6. Split & Complete: prominent text capture and mixed-value splitting suggestions.
7. Grounding spans: strict exact-text grounding per detail.
8. Real confidences: separate value_confidence and label_confidence based on genuine engine scores.
"""

import os
import re
import math
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple, Set
from collections import Counter

import cv2
import fitz  # PyMuPDF
import numpy as np

from app.core.config_loader import ConfigLoader
from app.core.preprocessing import load_image_bgr, preprocess_image
from app.core.learned_registry import LearnedRegistry
from app.core.structure_analyzer import PageStructureAnalyzer, PageRegion
from app.core.comprehensive_extractor import (
    PasswordProtectedException,
    EmptyFileException,
    DamagedFileException,
)

logger = logging.getLogger(__name__)


def _tesseract_ocr_page(page_num: int, img: np.ndarray) -> Optional[Any]:
    """Run pytesseract on a single page image and return an OCRResult with line-grouped text."""
    try:
        import pytesseract
        from app.core.interfaces import BoundingBox, OCRResult

        rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB) if img.ndim == 3 else img
        data = pytesseract.image_to_data(rgb, config="--psm 6", output_type=pytesseract.Output.DICT)
        n = len(data.get("text", []))
        boxes: List[BoundingBox] = []
        lines: Dict[Tuple[int, int, int], List[str]] = {}

        for i in range(n):
            txt = str(data["text"][i] or "").strip()
            if not txt:
                continue
            try:
                conf_raw = float(data["conf"][i])
            except Exception:
                conf_raw = -1.0
            conf = max(0.0, min(1.0, conf_raw / 100.0)) if conf_raw >= 0 else 0.75
            x0 = float(data["left"][i])
            y0 = float(data["top"][i])
            x1 = x0 + float(data["width"][i])
            y1 = y0 + float(data["height"][i])
            boxes.append(
                BoundingBox(
                    text=txt,
                    x0=x0,
                    y0=y0,
                    x1=x1,
                    y1=y1,
                    page=page_num,
                    confidence=conf,
                )
            )
            key = (
                int(data.get("block_num", [0] * n)[i]),
                int(data.get("par_num", [0] * n)[i]),
                int(data.get("line_num", [0] * n)[i]),
            )
            lines.setdefault(key, []).append(txt)

        full_text = "\n".join(" ".join(words) for _, words in sorted(lines.items())).strip()
        if not full_text:
            return None
        return OCRResult(
            full_text=full_text,
            pages_count=1,
            bounding_boxes=boxes,
            engine_name="tesseract",
            engine_version="pytesseract",
            page_methods=[f"page_{page_num}:tesseract"],
        )
    except Exception as tess_err:
        logger.debug(f"Tesseract fallback skipped on page {page_num}: {tess_err}")
        return None


def _run_page_ocr_with_fallback(
    page_num: int,
    prep_img: np.ndarray,
    raw_img: Optional[np.ndarray] = None,
    label: str = "page",
    quality: Optional[Dict[str, Any]] = None,
) -> Tuple[Any, str, bool, Dict[str, Any]]:
    """Cost-aware cascade: skip blank -> Tesseract (155ms) -> escalate to RapidOCR by quality score, never raw length."""
    from app.core.interfaces import OCRResult
    from app.core.ocr.ocr_quality import evaluate_ocr_quality
    from app.core.page_cascade import classify_visual_page_kind

    gray = cv2.cvtColor(prep_img, cv2.COLOR_BGR2GRAY) if prep_img.ndim == 3 else prep_img
    if float(np.std(gray)) < 5.0 or (float(np.mean(gray)) > 251.0 and float(np.std(gray)) < 12.0):
        blank_res = OCRResult(
            full_text="",
            pages_count=1,
            bounding_boxes=[],
            engine_name="skipped_blank",
            engine_version="cascade",
            page_methods=[f"page_{page_num}:skipped_blank"],
        )
        return blank_res, "skipped_blank", False, {}

    # Step 1: Primary OCR engine — PaddleOCR (PP-OCR / RapidOCR ONNX), avoiding duplicate OCR
    from app.core.settings import get_app_settings

    settings = get_app_settings()
    ocr_res: Optional[OCRResult] = None
    escalated = False

    if getattr(settings, "OCR_PADDLE_ENABLED", True):
        try:
            from app.core.ocr.paddle_provider import PaddleOCRProvider

            paddle_engine = PaddleOCRProvider.get_singleton(lang="en")
            paddle_res = paddle_engine.recognize_page_images({page_num: prep_img})
            if not paddle_res.full_text.strip() and raw_img is not None:
                paddle_res = paddle_engine.recognize_page_images({page_num: raw_img})
            if paddle_res.full_text.strip():
                ocr_res = paddle_res
        except Exception as p_err:
            logger.debug(f"Primary PaddleOCR skipped on {label} {page_num}: {p_err}")

    # Step 2: Fallback to Tesseract only when PaddleOCR is disabled or produced empty text
    if ocr_res is None or not ocr_res.full_text.strip():
        tess_res = _tesseract_ocr_page(page_num, prep_img)
        if tess_res is None and raw_img is not None:
            tess_res = _tesseract_ocr_page(page_num, raw_img)
        if tess_res is not None and tess_res.full_text.strip():
            ocr_res = tess_res
            escalated = getattr(settings, "OCR_PADDLE_ENABLED", True)

    if ocr_res is None:
        ocr_res = OCRResult(
            full_text="",
            pages_count=1,
            bounding_boxes=[],
            engine_name="tesseract",
            engine_version="empty",
            page_methods=[],
        )

    ocr_provider_used = getattr(ocr_res, "engine_name", "tesseract") or "tesseract"
    fallback_used = escalated
    provider_outputs_map: Dict[str, Any] = {}
    try:
        from app.core.ocr.ocr_router import get_ocr_router

        detected_kind = classify_visual_page_kind(prep_img, getattr(ocr_res, "full_text", "") or "", quality)
        is_handwritten = detected_kind in ("handwriting", "printed_plus_handwriting")
        routed = get_ocr_router().enhance_if_needed(
            ocr_res,
            {page_num: prep_img},
            is_handwritten_hint=is_handwritten,
        )
        ocr_res = routed["selected"]
        ocr_provider_used = routed["ocr_provider"]
        fallback_used = escalated or bool(routed["fallback_triggered"])
        provider_outputs_map = routed["provider_outputs"]
    except Exception as router_err:
        logger.warning(f"OCR router skipped on {label} {page_num}: {router_err}")

    return ocr_res, ocr_provider_used, fallback_used, provider_outputs_map


def split_tall_image_into_pages(img_bgr: np.ndarray) -> List[np.ndarray]:
    """Split a tall vertically stacked multi-page image into page-sized slices along whitespace gutters."""
    if img_bgr is None or img_bgr.size == 0:
        return []
    h, w = img_bgr.shape[:2]
    if w <= 0 or h < int(w * 2.2) or h < 2200:
        return [img_bgr]

    target_page_h = max(900, int(round(w * 1.414)))
    if h <= int(target_page_h * 1.35):
        return [img_bgr]

    gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY) if len(img_bgr.shape) == 3 else img_bgr
    cuts = [0]
    cur_y = 0
    margin = max(60, int(target_page_h * 0.15))
    while cur_y + int(target_page_h * 1.35) < h:
        ideal_y = cur_y + target_page_h
        y_lo = max(cur_y + 300, ideal_y - margin)
        y_hi = min(h - 300, ideal_y + margin)
        if y_hi > y_lo:
            row_means = gray[y_lo:y_hi, :].mean(axis=1)
            best_offset = int(np.argmax(row_means))
            cut_y = y_lo + best_offset
        else:
            cut_y = ideal_y
        cuts.append(cut_y)
        cur_y = cut_y
    cuts.append(h)

    slices = [img_bgr[cuts[i]:cuts[i + 1], :] for i in range(len(cuts) - 1) if cuts[i + 1] - cuts[i] >= 100]
    return slices if len(slices) > 1 else [img_bgr]


@dataclass
class LayoutSpan:
    text: str
    bbox: Tuple[float, float, float, float]
    font_size: float
    is_bold: bool
    is_italic: bool
    font_name: str
    confidence: float
    page: int


@dataclass
class LayoutLine:
    spans: List[LayoutSpan]
    text: str
    bbox: Tuple[float, float, float, float]
    font_size: float
    confidence: float
    page: int
    y_center: float


@dataclass
class LayoutBlock:
    lines: List[LayoutLine]
    text: str
    bbox: Tuple[float, float, float, float]
    font_size: float
    style: str
    reading_order: int
    block_role: str  # headline, paragraph, list, table, form_row, footer, decoration
    page: int
    confidence: float


@dataclass
class ExtractionOutput:
    fields: List[Dict[str, Any]]
    table_rows: List[Dict[str, Any]]
    tables: List[Dict[str, Any]] = field(default_factory=list)
    regions: List[Dict[str, Any]] = field(default_factory=list)
    lists: List[Dict[str, Any]] = field(default_factory=list)
    checkboxes: List[Dict[str, Any]] = field(default_factory=list)
    signatures: List[Dict[str, Any]] = field(default_factory=list)
    images_and_charts: List[Dict[str, Any]] = field(default_factory=list)
    codes: List[Dict[str, Any]] = field(default_factory=list)
    text_blocks: List[Dict[str, Any]] = field(default_factory=list)
    layout_blocks: List[Dict[str, Any]] = field(default_factory=list)
    dates: List[Dict[str, Any]] = field(default_factory=list)
    title_block: Optional[Dict[str, Any]] = None
    full_text: str = ""
    is_digital_text: bool = True
    page_count: int = 1
    page_conditions: List[Dict[str, Any]] = field(default_factory=list)
    pages_text: Dict[int, str] = field(default_factory=dict)
    key_details: List[Dict[str, Any]] = field(default_factory=list)
    more_details: List[Dict[str, Any]] = field(default_factory=list)
    preview_bytes: Optional[bytes] = None
    ocr_provider: str = "pymupdf_digital"
    fallback_triggered: bool = False
    provider_outputs: Dict[str, Any] = field(default_factory=dict)
    ocr_result: Optional[Any] = None
    page_read_info: List[Dict[str, Any]] = field(default_factory=list)


DATE_REGEX = re.compile(
    r"\b(?:"
    r"\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|"
    r"\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4}|"
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+\d{1,2},?\s+\d{4}|"
    r"\d{1,2}\s+(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+\d{4}"
    r")\b",
    re.IGNORECASE,
)

DECORATIVE_LINE_REGEX = re.compile(r"^[-=_*~.]{3,}$")
FOOTER_PAGE_NUM_REGEX = re.compile(r"^(?:page\s+\d+(?:\s+of\s+\d+)?|\d+\s*/\s*\d+|\d+)$", re.IGNORECASE)


class LayoutAwareExtractor:
    """Enterprise document layout and structured detail extraction engine."""

    def __init__(self, config_loader: Optional[ConfigLoader] = None):
        self.loader = config_loader or ConfigLoader.get_instance()
        self.registry = LearnedRegistry.get_instance()
        pipe_cfg = self.loader.pipeline_config
        conf_cfg = pipe_cfg.get("confidence", {})
        self.embedded_conf = float(conf_cfg.get("embedded_text_layer_confidence", 0.98))
        self.review_threshold = float(conf_cfg.get("field_review_threshold", 0.85))
        self.max_key_details = int(pipe_cfg.get("pipeline", {}).get("max_key_details", 8))
        self.structure_analyzer = PageStructureAnalyzer(self.loader)
        self._ocr_engine = None

    _file_cache: Dict[str, ExtractionOutput] = {}
    _file_cache_lock = __import__("threading").Lock()

    def _get_trocr_engine(self):
        if self._ocr_engine is None:
            from app.adapters.ocr import get_ocr_engine
            self._ocr_engine = get_ocr_engine()
        return self._ocr_engine

    def extract_from_file(self, file_path: str) -> ExtractionOutput:
        import hashlib

        file_sha: Optional[str] = None
        try:
            if os.path.exists(file_path) and 0 < os.path.getsize(file_path) <= 10 * 1024 * 1024:
                h = hashlib.sha256()
                with open(file_path, "rb") as hf:
                    for chunk in iter(lambda: hf.read(1024 * 1024), b""):
                        h.update(chunk)
                file_sha = h.hexdigest()
                with self._file_cache_lock:
                    cached = self._file_cache.get(file_sha)
                    if cached is not None:
                        return cached
        except Exception:
            file_sha = None

        ext = os.path.splitext(file_path)[1].lower()
        try:
            from app.core.file_type_support import detect_real_format
            real_ext, _ = detect_real_format(file_path, os.path.basename(file_path))
            if real_ext.startswith("."):
                ext = real_ext.lower()
        except Exception:
            pass
        if ext == ".pdf":
            out = self._extract_from_pdf(file_path)
        elif ext in [".png", ".jpg", ".jpeg", ".tiff", ".tif", ".bmp", ".webp", ".heic"]:
            out = self._extract_from_image(file_path)
        elif ext in [".docx", ".doc"]:
            out = self._extract_from_docx(file_path)
        elif ext in [".xlsx", ".xlsm"]:
            out = self._extract_from_xlsx(file_path)
        elif ext == ".csv":
            out = self._extract_from_csv(file_path)
        else:
            try:
                with open(file_path, "rb") as bf:
                    hdr = bf.read(4)
                if hdr == b"PK\x03\x04":
                    out = self._extract_from_docx(file_path)
                else:
                    out = self._extract_from_text_file(file_path)
            except Exception:
                out = self._extract_from_text_file(file_path)

        if file_sha and out.full_text.strip():
            with self._file_cache_lock:
                if len(self._file_cache) >= 128:
                    self._file_cache.pop(next(iter(self._file_cache)))
                self._file_cache[file_sha] = out
        return out

    # -------------------------------------------------------------------------
    # 1. Universal Document Reading
    # -------------------------------------------------------------------------
    def _extract_from_pdf(self, pdf_path: str) -> ExtractionOutput:
        if not os.path.exists(pdf_path) or os.path.getsize(pdf_path) == 0:
            raise EmptyFileException("This file is empty.")

        try:
            doc = fitz.open(pdf_path)
        except Exception as e:
            raise DamagedFileException(f"Corrupt or damaged PDF: {e}")

        if doc.is_encrypted:
            raise PasswordProtectedException("This file is password protected.")

        page_count = len(doc)
        all_blocks: List[LayoutBlock] = []
        page_conditions: List[Dict[str, Any]] = []
        page_dims: Dict[int, Tuple[float, float]] = {}
        is_digital_overall = True
        pdf_providers: List[str] = []
        pdf_fallback = False
        pdf_provider_outputs: Dict[str, Any] = {}

        for page_idx in range(page_count):
            page = doc[page_idx]
            page_num = page_idx + 1
            pw, ph = float(page.rect.width), float(page.rect.height)
            page_dims[page_num] = (pw, ph)
            page_dict = page.get_text("dict")
            raw_blocks = page_dict.get("blocks", [])

            # Check if digital text layer has sufficient content
            total_words = len(page.get_text("words"))

            if total_words >= 10:
                page_conditions.append({
                    "page": page_num,
                    "condition": "clean (digital)",
                    "orientation_degrees": 0,
                    "skew_angle": 0.0,
                    "denoised": False,
                    "blur_score": 100.0,
                    "noise_level": 0,
                    "confidence_penalty": 0.0,
                })
                page_blocks = self._parse_digital_pdf_blocks(raw_blocks, page_num, ph)
                all_blocks.extend(page_blocks)
            else:
                is_digital_overall = False
                pix = page.get_pixmap(dpi=150)
                img_np = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
                if pix.n == 4:
                    img_bgr = cv2.cvtColor(img_np, cv2.COLOR_RGBA2BGR)
                elif pix.n == 3:
                    img_bgr = cv2.cvtColor(img_np, cv2.COLOR_RGB2BGR)
                else:
                    img_bgr = cv2.cvtColor(img_np, cv2.COLOR_GRAY2BGR)

                _ph, _pw = img_bgr.shape[:2]
                if max(_ph, _pw) > 1280:
                    _ps = 1280.0 / float(max(_ph, _pw))
                    img_bgr = cv2.resize(img_bgr, (max(1, int(_pw * _ps)), max(1, int(_ph * _ps))), interpolation=cv2.INTER_AREA)

                prep_img, quality = preprocess_image(img_bgr)
                page_conditions.append({
                    "page": page_num,
                    "condition": quality["condition"],
                    "orientation_degrees": quality["orientation_degrees"],
                    "skew_angle": quality["skew_angle"],
                    "denoised": quality["denoised"],
                    "blur_score": quality["blur_score"],
                    "noise_level": quality["noise_level"],
                    "confidence_penalty": quality["confidence_penalty"],
                })

                _, png_buf = cv2.imencode(".png", prep_img)
                ocr_res, _prov, _fb, _pout = _run_page_ocr_with_fallback(
                    page_num, prep_img, raw_img=img_bgr, label="PDF page", quality=quality
                )
                if _fb:
                    pdf_fallback = True
                pdf_providers.append(_prov)
                pdf_provider_outputs.update(_pout)
                penalty = quality["confidence_penalty"]
                page_blocks = self._parse_ocr_into_blocks(ocr_res, page_num, prep_img.shape[0], penalty)
                all_blocks.extend(page_blocks)

        # Detect repeating margin headers and footers across multi-page documents
        repeating_headers: Set[str] = set()
        repeating_footers: Set[str] = set()
        if page_count > 1:
            header_cand = Counter()
            footer_cand = Counter()
            for b in all_blocks:
                b_ph = page_dims.get(b.page, (595.0, 842.0))[1]
                t_cl = b.text.strip()
                if not t_cl:
                    continue
                if b.bbox[1] <= 55.0 and len(t_cl.split()) <= 10:
                    header_cand[t_cl] += 1
                elif b.bbox[3] >= (b_ph - 55.0) and len(t_cl.split()) <= 10:
                    footer_cand[t_cl] += 1
            for t_txt, cnt in header_cand.items():
                if cnt >= 2:
                    repeating_headers.add(t_txt)
            for t_txt, cnt in footer_cand.items():
                if cnt >= 2:
                    repeating_footers.add(t_txt)

        # Execute Page Structure Analysis across all pages
        all_regions: List[PageRegion] = []
        for page_idx in range(page_count):
            p_obj = doc[page_idx]
            p_num = page_idx + 1
            pw_p, ph_p = page_dims[p_num]
            p_blks = [b for b in all_blocks if b.page == p_num]
            p_regs = self.structure_analyzer.analyze_page_structures(
                page_num=p_num,
                blocks=p_blks,
                pw=pw_p,
                ph=ph_p,
                doc_page=p_obj,
                repeating_headers=repeating_headers,
                repeating_footers=repeating_footers,
            )
            all_regions.extend(p_regs)

        doc.close()
        out = self._build_extraction_output(all_blocks, is_digital_overall, page_count, page_conditions, page_dims, all_regions)
        out.ocr_provider = pdf_providers[-1] if (not is_digital_overall and pdf_providers) else "pymupdf_digital"
        out.fallback_triggered = bool(pdf_fallback)
        out.provider_outputs = pdf_provider_outputs
        try:
            from app.core.page_cascade import build_page_read_entry, detect_real_file_type
            real_ft = detect_real_file_type(pdf_path)
            cond_by_p = {c.get("page"): c for c in page_conditions if isinstance(c, dict)}
            out.page_read_info = [
                build_page_read_entry(
                    page_num=p_n,
                    real_file_type=real_ft,
                    has_text_layer=not bool(cond_by_p.get(p_n)),
                    page_kind="digital_text" if not cond_by_p.get(p_n) else "printed_scan",
                    reader_used="pymupdf_digital" if not cond_by_p.get(p_n) else out.ocr_provider,
                    quality=cond_by_p.get(p_n),
                    text=out.pages_text.get(p_n, ""),
                    escalated=bool(pdf_fallback),
                )
                for p_n in range(1, page_count + 1)
            ]
        except Exception:
            pass
        return out

    def _extract_pages_from_bgr_list(self, pages_bgr: List[np.ndarray], file_label: str) -> ExtractionOutput:
        """Preprocess and OCR a list of page BGR images (from multi-frame images or tall stacked pages)."""
        all_blocks: List[LayoutBlock] = []
        page_conditions: List[Dict[str, Any]] = []
        page_dims: Dict[int, Tuple[float, float]] = {}
        all_regions: List[PageRegion] = []
        first_preview: Optional[bytes] = None
        providers_seen: List[str] = []
        any_fallback = False
        provider_outputs_map: Dict[str, Any] = {}

        for f_idx, arr_bgr in enumerate(pages_bgr, start=1):
            _ph, _pw = arr_bgr.shape[:2]
            if max(_ph, _pw) > 1280:
                _ps = 1280.0 / float(max(_ph, _pw))
                arr_bgr = cv2.resize(arr_bgr, (max(1, int(_pw * _ps)), max(1, int(_ph * _ps))), interpolation=cv2.INTER_AREA)
            prep_img, quality = preprocess_image(arr_bgr)
            page_conditions.append({
                "page": f_idx,
                "condition": quality["condition"],
                "orientation_degrees": quality["orientation_degrees"],
                "skew_angle": quality["skew_angle"],
                "denoised": quality["denoised"],
                "blur_score": quality["blur_score"],
                "noise_level": quality["noise_level"],
                "confidence_penalty": quality["confidence_penalty"],
            })
            _, png_buf = cv2.imencode(".png", prep_img)
            if first_preview is None:
                first_preview = png_buf.tobytes()

            ocr_res, _prov, _fb, _pout = _run_page_ocr_with_fallback(
                f_idx, prep_img, raw_img=arr_bgr, label=f"{file_label} page", quality=quality
            )
            if _fb:
                any_fallback = True
            providers_seen.append(_prov)
            provider_outputs_map.update(_pout)

            page_dims[f_idx] = (float(prep_img.shape[1]), float(prep_img.shape[0]))
            p_blocks = self._parse_ocr_into_blocks(ocr_res, f_idx, prep_img.shape[0], quality["confidence_penalty"])
            all_blocks.extend(p_blocks)
            all_regions.extend(self.structure_analyzer.analyze_page_structures(
                page_num=f_idx,
                blocks=p_blocks,
                pw=float(prep_img.shape[1]),
                ph=float(prep_img.shape[0]),
                doc_page=None,
                page_img=prep_img,
            ))

        out = self._build_extraction_output(all_blocks, False, len(pages_bgr), page_conditions, page_dims, all_regions)
        out.preview_bytes = first_preview
        out.ocr_provider = providers_seen[-1] if providers_seen else "paddleocr:en"
        out.fallback_triggered = any_fallback
        out.provider_outputs = provider_outputs_map
        return out

    def _extract_from_image(self, img_path: str) -> ExtractionOutput:
        if not os.path.exists(img_path) or os.path.getsize(img_path) == 0:
            raise EmptyFileException("This file is empty.")

        # Handle multi-frame images (TIFF, animated PNG/APNG, GIF, WebP) page by page
        ext = os.path.splitext(img_path)[1].lower()
        if ext in (".tif", ".tiff", ".png", ".apng", ".gif", ".webp"):
            try:
                from PIL import Image, ImageSequence
                with Image.open(img_path) as pil_img:
                    n_frames = getattr(pil_img, "n_frames", 1)
                    if n_frames > 1:
                        frames_bgr = [
                            cv2.cvtColor(np.array(frame.convert("RGB")), cv2.COLOR_RGB2BGR)
                            for frame in ImageSequence.Iterator(pil_img)
                        ]
                        return self._extract_pages_from_bgr_list(frames_bgr, os.path.basename(img_path))
            except Exception as te:
                logger.debug(f"Multi-frame image check fallback to single-frame: {te}")

        img_bgr = load_image_bgr(img_path)
        if img_bgr is None:
            raise DamagedFileException("Unable to decode image.")

        if img_bgr is None:
            raise DamagedFileException("Unable to decode image file.")

        tall_slices = split_tall_image_into_pages(img_bgr)
        if len(tall_slices) > 1:
            return self._extract_pages_from_bgr_list(tall_slices, os.path.basename(img_path))

        # Downscale oversized images (>1280px max side) before preprocessing & OCR for 2-5x speedup and lower RAM
        _ih, _iw = img_bgr.shape[:2]
        if max(_ih, _iw) > 1280:
            _scale = 1280.0 / float(max(_ih, _iw))
            img_bgr = cv2.resize(img_bgr, (max(1, int(_iw * _scale)), max(1, int(_ih * _scale))), interpolation=cv2.INTER_AREA)

        prep_img, quality = preprocess_image(img_bgr)
        page_condition = {
            "page": 1,
            "condition": quality["condition"],
            "orientation_degrees": quality["orientation_degrees"],
            "skew_angle": quality["skew_angle"],
            "denoised": quality["denoised"],
            "blur_score": quality["blur_score"],
            "noise_level": quality["noise_level"],
            "confidence_penalty": quality["confidence_penalty"],
        }

        _, png_buf = cv2.imencode(".png", prep_img)
        ocr_res, ocr_provider_used, fallback_used, provider_outputs_map = _run_page_ocr_with_fallback(
            1, prep_img, raw_img=img_bgr, label="image", quality=quality
        )
        penalty = quality["confidence_penalty"]
        page_dims = {1: (float(prep_img.shape[1]), float(prep_img.shape[0]))}

        # Check if the OCR read is mostly gibberish
        all_words = getattr(ocr_res, "bounding_boxes", []) or []
        if all_words:
            valid_word_count = 0
            junk_count = 0
            for w in all_words:
                txt = getattr(w, "text", "").strip()
                if not txt:
                    continue
                alnum_chars = sum(1 for ch in txt if ch.isalnum())
                if alnum_chars >= 2 and len(txt) >= 2:
                    has_vowel_or_num = any(ch in "aeiouy0123456789" for ch in txt.lower())
                    if has_vowel_or_num and getattr(w, "confidence", 1.0) >= 0.30:
                        valid_word_count += 1
                    else:
                        junk_count += 1
                else:
                    junk_count += 1

            total_tokens = valid_word_count + junk_count
            if total_tokens >= 8 and (valid_word_count / max(1, total_tokens)) < 0.25:
                logger.warning(f"Gibberish detected on image: valid={valid_word_count}, junk={junk_count}")
                page_condition["condition"] = "This page is hard to read"
                out = self._build_extraction_output([], False, 1, [page_condition], page_dims, [])
                out.preview_bytes = png_buf.tobytes()
                out.fields = []
                out.table_rows = []
                out.tables = []
                out.full_text = ""
                return out

        page_blocks = self._parse_ocr_into_blocks(ocr_res, 1, prep_img.shape[0], penalty)
        img_regions = self.structure_analyzer.analyze_page_structures(
            page_num=1,
            blocks=page_blocks,
            pw=float(prep_img.shape[1]),
            ph=float(prep_img.shape[0]),
            doc_page=None,
            page_img=prep_img,
        )
        out = self._build_extraction_output(page_blocks, False, 1, [page_condition], page_dims, img_regions)
        out.preview_bytes = png_buf.tobytes()
        out.ocr_provider = ocr_provider_used
        out.fallback_triggered = fallback_used
        out.provider_outputs = provider_outputs_map
        out.ocr_result = ocr_res
        try:
            from app.core.page_cascade import build_page_read_entry, classify_visual_page_kind, detect_real_file_type
            p_kind = classify_visual_page_kind(prep_img, getattr(ocr_res, "full_text", ""), page_condition)
            out.page_read_info = [
                build_page_read_entry(
                    page_num=1,
                    real_file_type=detect_real_file_type(img_path),
                    has_text_layer=False,
                    page_kind=p_kind,
                    reader_used=ocr_provider_used,
                    quality=page_condition,
                    text=getattr(ocr_res, "full_text", ""),
                    escalated=fallback_used,
                    needs_review=(p_kind in ("blank", "not_a_document", "handwriting")),
                )
            ]
        except Exception:
            pass
        return out

    def _extract_from_docx(self, docx_path: str) -> ExtractionOutput:
        """Parse Word-processor (.docx) file with a real document reader: paragraphs, tables, headers.
        Never read raw binary or archive paths as text."""
        if not os.path.exists(docx_path) or os.path.getsize(docx_path) == 0:
            raise EmptyFileException("This file is empty.")

        try:
            import docx
            doc = docx.Document(docx_path)
        except Exception as e:
            logger.warning(f"Could not open docx file {docx_path}: {e}")
            raise DamagedFileException(f"Could not open this file: {e}")

        page_blocks: List[LayoutBlock] = []
        y_cursor = 40.0
        reading_idx = 1
        page_num = 1
        pw, ph = 600.0, 850.0

        for p in doc.paragraphs:
            txt = p.text.strip()
            if not txt:
                y_cursor += 12.0
                continue
            
            style_name = p.style.name.lower() if p.style else ""
            is_heading = "heading" in style_name or "title" in style_name
            font_size = 14.0 if is_heading else 10.0
            role = "headline" if is_heading else ("form_row" if ":" in txt else "paragraph")
            
            span = LayoutSpan(
                text=txt,
                bbox=(40.0, y_cursor, 560.0, y_cursor + (font_size * 1.3)),
                font_size=font_size,
                is_bold=is_heading or any(r.bold for r in p.runs),
                is_italic=any(r.italic for r in p.runs),
                font_name="Calibri",
                confidence=self.embedded_conf,
                page=page_num,
            )
            layout_line = LayoutLine([span], txt, span.bbox, font_size, self.embedded_conf, page_num, y_cursor + (font_size * 0.65))
            page_blocks.append(LayoutBlock(
                lines=[layout_line],
                text=txt,
                bbox=span.bbox,
                font_size=font_size,
                style="bold" if is_heading else "regular",
                reading_order=reading_idx,
                block_role=role,
                page=page_num,
                confidence=self.embedded_conf,
            ))
            reading_idx += 1
            y_cursor += (font_size * 1.5) + 6.0

        for tbl in doc.tables:
            y_cursor += 15.0
            for r_idx, row in enumerate(tbl.rows):
                row_cells_txt = [c.text.strip() for c in row.cells]
                row_str = " | ".join(row_cells_txt)
                if not any(row_cells_txt):
                    continue
                is_hdr = (r_idx == 0)
                font_size = 10.0
                span = LayoutSpan(
                    text=row_str,
                    bbox=(40.0, y_cursor, 560.0, y_cursor + 16.0),
                    font_size=font_size,
                    is_bold=is_hdr,
                    is_italic=False,
                    font_name="Calibri",
                    confidence=self.embedded_conf,
                    page=page_num,
                )
                layout_line = LayoutLine([span], row_str, span.bbox, font_size, self.embedded_conf, page_num, y_cursor + 8.0)
                page_blocks.append(LayoutBlock(
                    lines=[layout_line],
                    text=row_str,
                    bbox=span.bbox,
                    font_size=font_size,
                    style="bold" if is_hdr else "regular",
                    reading_order=reading_idx,
                    block_role="table",
                    page=page_num,
                    confidence=self.embedded_conf,
                ))
                reading_idx += 1
                y_cursor += 20.0

        total_h = max(ph, y_cursor + 60.0)
        page_dims = {page_num: (pw, total_h)}
        page_condition = {
            "page": page_num,
            "condition": "clean (word document)",
            "orientation_degrees": 0,
            "skew_angle": 0.0,
            "denoised": False,
            "blur_score": 100.0,
            "noise_level": 0,
            "confidence_penalty": 0.0,
        }
        regs = self.structure_analyzer.analyze_page_structures(
            page_num=page_num,
            blocks=page_blocks,
            pw=pw,
            ph=total_h,
        )
        out = self._build_extraction_output(page_blocks, True, 1, [page_condition], page_dims, regs)
        try:
            from app.workers.vision_pipeline import render_docx_to_png_bytes
            out.preview_bytes = render_docx_to_png_bytes(docx_path)
        except Exception as pe:
            logger.warning(f"Could not render docx preview: {pe}")
        return out

    def _rows_to_blocks(
        self, rows: List[List[str]], condition_label: str, page_num: int = 1
    ) -> Tuple[List[LayoutBlock], Tuple[float, float], Dict[str, Any]]:
        """Convert tabular rows (from XLSX or CSV) into structured LayoutBlocks for a single page/sheet."""
        page_blocks: List[LayoutBlock] = []
        pw, ph = 600.0, 800.0
        y_cursor = 40.0
        reading_idx = 1

        if not rows:
            return page_blocks, (pw, ph), {}

        # Find the best header row (first row with >=2 non-empty cells, or rows[0] if none)
        header_idx = 0
        for idx, r in enumerate(rows[:10]):
            non_empty = sum(1 for c in r if str(c).strip())
            if non_empty >= 2:
                header_idx = idx
                break
        headers = [str(c).strip() for c in rows[header_idx]] if rows else []
        has_headers = sum(1 for h in headers if h) >= 2 and len(rows) > header_idx + 1

        for r_idx, row in enumerate(rows):
            cells = [str(c).strip() for c in row]
            if not any(cells):
                continue
            if r_idx <= header_idx or not has_headers:
                text_lines = [" | ".join(c for c in cells if c)]
            else:
                pairs = []
                for i, cell_val in enumerate(cells):
                    if not cell_val:
                        continue
                    hdr = headers[i] if i < len(headers) and headers[i] else f"Column {i + 1}"
                    pairs.append(f"{hdr}: {cell_val}")
                text_lines = pairs if pairs else [" | ".join(c for c in cells if c)]

            for line_txt in text_lines:
                if not line_txt.strip():
                    continue
                span = LayoutSpan(
                    text=line_txt,
                    bbox=(40.0, y_cursor, pw - 40.0, y_cursor + 16.0),
                    font_size=10.5 if r_idx == 0 else 10.0,
                    is_bold=(r_idx == 0),
                    is_italic=False,
                    font_name="Calibri",
                    confidence=self.embedded_conf,
                    page=page_num,
                )
                layout_line = LayoutLine([span], line_txt, span.bbox, span.font_size, self.embedded_conf, page_num, y_cursor + 8.0)
                role = "table" if r_idx == 0 else "form_row"
                page_blocks.append(LayoutBlock(
                    lines=[layout_line],
                    text=line_txt,
                    bbox=span.bbox,
                    font_size=span.font_size,
                    style="bold" if r_idx == 0 else "regular",
                    reading_order=reading_idx,
                    block_role=role,
                    page=page_num,
                    confidence=self.embedded_conf,
                ))
                reading_idx += 1
                y_cursor += 20.0

        total_h = max(ph, y_cursor + 60.0)
        page_condition = {
            "page": page_num,
            "condition": condition_label,
            "orientation_degrees": 0,
            "skew_angle": 0.0,
            "denoised": False,
            "blur_score": 100.0,
            "noise_level": 0,
            "confidence_penalty": 0.0,
        }
        return page_blocks, (pw, total_h), page_condition

    def _rows_to_extraction_output(self, rows: List[List[str]], condition_label: str) -> ExtractionOutput:
        """Convert tabular rows (from XLSX or CSV) into an ExtractionOutput."""
        if not rows:
            raise EmptyFileException("No readable rows found in tabular document")
        page_blocks, (pw, total_h), page_condition = self._rows_to_blocks(rows, condition_label, page_num=1)
        regs = self.structure_analyzer.analyze_page_structures(
            page_num=1,
            blocks=page_blocks,
            pw=pw,
            ph=total_h,
        )
        return self._build_extraction_output(page_blocks, True, 1, [page_condition], {1: (pw, total_h)}, regs)

    def _extract_from_xlsx(self, xlsx_path: str) -> ExtractionOutput:
        try:
            import openpyxl
            use_readonly = os.path.getsize(xlsx_path) > 10 * 1024 * 1024
            wb = openpyxl.load_workbook(xlsx_path, read_only=use_readonly, data_only=True)
        except Exception as e:
            logger.warning(f"Could not open xlsx file {xlsx_path}: {e}")
            raise DamagedFileException("Could not open this spreadsheet")

        merged_blocks: List[LayoutBlock] = []
        page_dims: Dict[int, Tuple[float, float]] = {}
        page_conditions: List[Dict[str, Any]] = []
        try:
            for s_idx, sheet in enumerate(wb.worksheets, start=1):
                sheet_rows = [
                    [str(v).strip() if v is not None else "" for v in row]
                    for row in sheet.iter_rows(values_only=True)
                ]
                # Propagate merged-cell values across their full merged ranges when available
                if not use_readonly and getattr(sheet, "merged_cells", None):
                    for m_range in list(sheet.merged_cells.ranges):
                        top_val = ""
                        r0, c0 = m_range.min_row - 1, m_range.min_col - 1
                        if 0 <= r0 < len(sheet_rows) and 0 <= c0 < len(sheet_rows[r0]):
                            top_val = sheet_rows[r0][c0]
                        if top_val:
                            for rr in range(m_range.min_row - 1, min(m_range.max_row, len(sheet_rows))):
                                for cc in range(m_range.min_col - 1, min(m_range.max_col, len(sheet_rows[rr]))):
                                    if not sheet_rows[rr][cc]:
                                        sheet_rows[rr][cc] = top_val

                sheet_rows = [r for r in sheet_rows if any(r)]
                if not sheet_rows:
                    continue
                sheet_blocks, dim, pc = self._rows_to_blocks(sheet_rows, f"clean (spreadsheet: {sheet.title})", page_num=s_idx)
                merged_blocks.extend(sheet_blocks)
                page_dims[s_idx] = dim
                page_conditions.append(pc)
        finally:
            wb.close()

        if not merged_blocks:
            raise EmptyFileException("No readable rows found in tabular document")
        return self._build_extraction_output(merged_blocks, True, len(page_dims), page_conditions, page_dims, {})

    def _extract_from_csv(self, csv_path: str) -> ExtractionOutput:
        import csv
        try:
            with open(csv_path, "r", encoding="utf-8", errors="ignore", newline="") as f:
                rows = [row for row in csv.reader(f) if any(str(c).strip() for c in row)]
        except Exception as e:
            logger.warning(f"Could not open csv file {csv_path}: {e}")
            raise DamagedFileException("Could not open this CSV file")
        return self._rows_to_extraction_output(rows, "clean (csv)")

    def _extract_from_text_file(self, txt_path: str) -> ExtractionOutput:
        try:
            with open(txt_path, "rb") as f:
                raw_bytes = f.read()
        except Exception:
            raw_bytes = b""

        if b"\x00" in raw_bytes[:1024] or raw_bytes.startswith(b"PK\x03\x04"):
            logger.warning(f"Binary container detected in text reader: {txt_path}")
            raise DamagedFileException("Could not open this file")

        content = raw_bytes.decode("utf-8", errors="ignore")

        page_blocks: List[LayoutBlock] = []
        for idx, line in enumerate(content.splitlines()):
            if not line.strip():
                continue
            span = LayoutSpan(
                text=line.strip(),
                bbox=(0.0, idx * 20.0, 500.0, idx * 20.0 + 15.0),
                font_size=10.0,
                is_bold=False,
                is_italic=False,
                font_name="Courier",
                confidence=self.embedded_conf,
                page=1,
            )
            layout_line = LayoutLine([span], line.strip(), span.bbox, 10.0, self.embedded_conf, 1, idx * 20.0 + 7.5)
            role = "form_row" if any(sep in line for sep in [":", " - ", " = "]) else "paragraph"
            page_blocks.append(LayoutBlock(
                lines=[layout_line],
                text=line.strip(),
                bbox=span.bbox,
                font_size=10.0,
                style="regular",
                reading_order=idx + 1,
                block_role=role,
                page=1,
                confidence=self.embedded_conf,
            ))

        page_condition = {
            "page": 1,
            "condition": "clean (text layer)",
            "orientation_degrees": 0,
            "skew_angle": 0.0,
            "denoised": False,
            "blur_score": 100.0,
            "noise_level": 0,
            "confidence_penalty": 0.0,
        }
        page_dims = {1: (600.0, 800.0)}
        txt_regions = self.structure_analyzer.analyze_page_structures(
            page_num=1,
            blocks=page_blocks,
            pw=600.0,
            ph=800.0,
        )
        return self._build_extraction_output(page_blocks, True, 1, [page_condition], page_dims, txt_regions)

    # -------------------------------------------------------------------------
    # Layout Block Construction & Role Classification
    # -------------------------------------------------------------------------
    def _parse_digital_pdf_blocks(self, raw_blocks: List[Dict[str, Any]], page_num: int, page_height: float) -> List[LayoutBlock]:
        """Convert digital PDF text into LayoutBlocks using median word height baseline clustering."""
        all_spans_data = []
        for b in raw_blocks:
            if b.get("type") != 0:
                continue
            for rl in b.get("lines", []):
                for s in rl.get("spans", []):
                    text = s.get("text", "")
                    if text.strip():
                        all_spans_data.append(s)

        if not all_spans_data:
            return []

        # Step 3: Two words belong to the same line when vertical centres are within half median word height
        heights = [max(1.0, float(s.get("bbox", (0, 0, 0, 0))[3]) - float(s.get("bbox", (0, 0, 0, 0))[1])) for s in all_spans_data]
        med_h = float(np.median(heights)) if heights else 12.0
        vert_tol = 0.5 * med_h

        spans_sorted = sorted(
            all_spans_data,
            key=lambda s: ((float(s.get("bbox", (0, 0, 0, 0))[1]) + float(s.get("bbox", (0, 0, 0, 0))[3])) / 2.0, float(s.get("bbox", (0, 0, 0, 0))[0]))
        )

        clusters: List[Dict[str, Any]] = []
        for s in spans_sorted:
            sb = s.get("bbox", (0, 0, 0, 0))
            sy = (float(sb[1]) + float(sb[3])) / 2.0
            best_c = None
            best_dist = 999999.0
            for c in clusters:
                dist = abs(sy - c["y_center"])
                if dist <= vert_tol and dist < best_dist:
                    best_dist = dist
                    best_c = c
            if best_c is not None:
                best_c["spans"].append(s)
                best_c["y_center"] = sum((float(item.get("bbox", (0, 0, 0, 0))[1]) + float(item.get("bbox", (0, 0, 0, 0))[3])) / 2.0 for item in best_c["spans"]) / len(best_c["spans"])
            else:
                clusters.append({"y_center": sy, "spans": [s]})

        clusters.sort(key=lambda c: c["y_center"])

        layout_lines: List[LayoutLine] = []
        for c in clusters:
            c["spans"].sort(key=lambda s: float(s.get("bbox", (0, 0, 0, 0))[0]))
            spans: List[LayoutSpan] = []
            for s in c["spans"]:
                flags = s.get("flags", 0)
                is_bold = bool(flags & 2 ** 4) or "bold" in s.get("font", "").lower()
                is_italic = bool(flags & 2 ** 1) or "italic" in s.get("font", "").lower()
                spans.append(LayoutSpan(
                    text=s.get("text", "").strip(),
                    bbox=tuple(float(v) for v in s.get("bbox", (0, 0, 0, 0))),
                    font_size=float(s.get("size", 10.0)),
                    is_bold=is_bold,
                    is_italic=is_italic,
                    font_name=s.get("font", "Unknown"),
                    confidence=self.embedded_conf,
                    page=page_num,
                ))

            parts = []
            for s_idx, sp in enumerate(spans):
                if s_idx > 0 and sp.bbox[0] - spans[s_idx - 1].bbox[2] >= 3.0:
                    parts.append(" ")
                parts.append(sp.text)
            line_text = "".join(parts).strip()
            if not line_text:
                continue

            x0 = min(sp.bbox[0] for sp in spans)
            y0 = min(sp.bbox[1] for sp in spans)
            x1 = max(sp.bbox[2] for sp in spans)
            y1 = max(sp.bbox[3] for sp in spans)
            max_size = max(sp.font_size for sp in spans)
            min_conf = min(sp.confidence for sp in spans)

            layout_lines.append(LayoutLine(
                spans=spans,
                text=line_text,
                bbox=(x0, y0, x1, y1),
                font_size=max_size,
                confidence=min_conf,
                page=page_num,
                y_center=(y0 + y1) / 2.0,
            ))

        blocks: List[LayoutBlock] = []
        reading_order = 1
        for line in layout_lines:
            is_bold_line = any(s.is_bold for s in line.spans)
            style = "bold" if is_bold_line else ("heading" if line.font_size >= 14.0 else "regular")
            role = self._classify_block_role([line], line.bbox, line.font_size, is_bold_line, page_height)
            blocks.append(LayoutBlock(
                lines=[line],
                text=line.text,
                bbox=line.bbox,
                font_size=line.font_size,
                style=style,
                reading_order=reading_order,
                block_role=role,
                page=page_num,
                confidence=line.confidence,
            ))
            reading_order += 1

        return blocks

    def _parse_ocr_into_blocks(self, ocr_res: Any, page_num: int, page_height: float, penalty: float) -> List[LayoutBlock]:
        """Convert OCR bounding boxes into LayoutBlocks using median word height baseline clustering."""
        if not ocr_res.bounding_boxes:
            return []

        boxes = list(ocr_res.bounding_boxes)
        heights = [max(1.0, float(b.y1 - b.y0)) for b in boxes]
        med_h = float(np.median(heights)) if heights else 12.0
        vert_tol = 0.5 * med_h

        # Sort words primarily by vertical center
        boxes_sorted = sorted(boxes, key=lambda b: (float(b.y0 + b.y1) / 2.0, float(b.x0)))

        clusters: List[Dict[str, Any]] = []
        for b in boxes_sorted:
            by = (float(b.y0) + float(b.y1)) / 2.0
            best_c = None
            best_dist = 999999.0
            for c in clusters:
                dist = abs(by - c["y_center"])
                if dist <= vert_tol and dist < best_dist:
                    best_dist = dist
                    best_c = c
            if best_c is not None:
                best_c["words"].append(b)
                best_c["y_center"] = sum((float(item.y0) + float(item.y1)) / 2.0 for item in best_c["words"]) / len(best_c["words"])
            else:
                clusters.append({"y_center": by, "words": [b]})

        clusters.sort(key=lambda c: c["y_center"])

        layout_lines: List[LayoutLine] = []
        for c in clusters:
            c["words"].sort(key=lambda b: float(b.x0))
            spans = []
            for b in c["words"]:
                raw_c = getattr(b, "confidence", 1.0)
                conf = max(0.20, float(raw_c) - penalty)
                spans.append(LayoutSpan(
                    text=b.text,
                    bbox=(float(b.x0), float(b.y0), float(b.x1), float(b.y1)),
                    font_size=max(8.0, float(b.y1 - b.y0)),
                    is_bold=False,
                    is_italic=False,
                    font_name="OCR",
                    confidence=conf,
                    page=page_num,
                ))
            line_text = " ".join(s.text for s in spans).strip()
            if not line_text:
                continue
            x0 = min(s.bbox[0] for s in spans)
            y0 = min(s.bbox[1] for s in spans)
            x1 = max(s.bbox[2] for s in spans)
            y1 = max(s.bbox[3] for s in spans)
            lowest_conf = min(s.confidence for s in spans)
            layout_lines.append(LayoutLine(
                spans=spans,
                text=line_text,
                bbox=(x0, y0, x1, y1),
                font_size=max(s.font_size for s in spans),
                confidence=lowest_conf,
                page=page_num,
                y_center=(y0 + y1) / 2.0,
            ))

        blocks: List[LayoutBlock] = []
        reading_order = 1
        for line in layout_lines:
            role = self._classify_block_role([line], line.bbox, line.font_size, False, page_height)
            blocks.append(LayoutBlock(
                lines=[line],
                text=line.text,
                bbox=line.bbox,
                font_size=line.font_size,
                style="regular",
                reading_order=reading_order,
                block_role=role,
                page=page_num,
                confidence=line.confidence,
            ))
            reading_order += 1

        return blocks

    def _classify_block_role(
        self,
        lines: List[LayoutLine],
        bbox: Tuple[float, float, float, float],
        font_size: float,
        is_bold: bool,
        page_height: float,
    ) -> str:
        text = " ".join(l.text.strip() for l in lines).strip()
        y0, y1 = bbox[1], bbox[3]

        # 1. Decoration / Divider
        if DECORATIVE_LINE_REGEX.match(text) or font_size <= 6.5:
            return "decoration"

        # 2. Footer (bottom 12% of page with page number or copyright)
        if y1 >= (page_height * 0.88):
            if FOOTER_PAGE_NUM_REGEX.match(text) or any(w in text.lower() for w in ["page", "copyright", "all rights reserved"]):
                return "footer"

        # 3. Headline (large font or bold at the top of the page)
        if (font_size >= 14.0 or (is_bold and font_size >= 12.0)) and len(text.split()) <= 10:
            return "headline"

        # 4. Form Row (contains key-value separator, or prompt/value format)
        if any(sep in text for sep in [":", " - ", " = ", "\t"]) and len(lines) <= 2:
            return "form_row"

        # 5. List item
        if text.startswith(("•", "-", "*")) or re.match(r"^\d+[\.\)]\s+", text):
            return "list"

        # 6. Table row candidate (multiple horizontal aligned columns or multi-space column gaps)
        column_gaps = len(re.findall(r"\s{2,}|\t", text))
        if (len(lines[0].spans) >= 3 or column_gaps >= 2) and not any(sep in text for sep in [":", " = "]):
            return "table"

        # 7. Default to paragraph
        return "paragraph"

    # -------------------------------------------------------------------------
    # 2. Candidate Detail Extraction & Filtering
    # -------------------------------------------------------------------------
    def _normalize_bbox(self, bbox: Tuple[float, float, float, float], pw: float, ph: float) -> List[float]:
        """Convert points/pixel bbox (x0, y0, x1, y1) to normalized [ymin, xmin, ymax, xmax] 0-1000 covering full text span."""
        if not bbox or len(bbox) != 4:
            return [0.0, 0.0, 100.0, 100.0]
        x0, y0, x1, y1 = bbox
        w = max(1.0, float(pw))
        h = max(1.0, float(ph))
        pad_x = 1.5
        pad_y = 0.5
        ymin = max(0.0, round(((y0 - pad_y) / h) * 1000, 1))
        xmin = max(0.0, round(((x0 - pad_x) / w) * 1000, 1))
        ymax = min(1000.0, round(((y1 + pad_y) / h) * 1000, 1))
        xmax = min(1000.0, round(((x1 + pad_x) / w) * 1000, 1))
        return [ymin, xmin, ymax, xmax]

    def _split_line_into_cells(self, line: LayoutLine) -> List[Dict[str, Any]]:
        """Split a LayoutLine into horizontal column cells with accurate bounding coordinates."""
        if len(line.spans) >= 2:
            sorted_spans = sorted(line.spans, key=lambda s: s.bbox[0])
            grouped: List[List[LayoutSpan]] = []
            curr_group = [sorted_spans[0]]
            for s in sorted_spans[1:]:
                prev_x1 = max(sp.bbox[2] for sp in curr_group)
                if s.bbox[0] - prev_x1 >= 8.0:
                    grouped.append(curr_group)
                    curr_group = [s]
                else:
                    curr_group.append(s)
            if curr_group:
                grouped.append(curr_group)

            if len(grouped) >= 2:
                cells = []
                for grp in grouped:
                    txt = " ".join(sp.text for sp in grp).strip()
                    if txt:
                        cells.append({
                            "text": txt,
                            "x0": min(sp.bbox[0] for sp in grp),
                            "x1": max(sp.bbox[2] for sp in grp),
                            "y0": min(sp.bbox[1] for sp in grp),
                            "y1": max(sp.bbox[3] for sp in grp),
                            "confidence": sum(sp.confidence for sp in grp) / len(grp),
                        })
                if len(cells) >= 2:
                    return cells

        raw_text = line.text.strip()
        parts = [p.strip() for p in re.split(r"\s{2,}|\t", raw_text) if p.strip()]
        if len(parts) >= 2:
            lx0, ly0, lx1, ly1 = line.bbox
            total_chars = max(1, sum(len(p) for p in parts))
            line_w = max(10.0, lx1 - lx0)
            cur_x = lx0
            cells = []
            for p in parts:
                p_len_ratio = len(p) / total_chars
                cell_w = line_w * p_len_ratio
                cells.append({
                    "text": p,
                    "x0": cur_x,
                    "x1": cur_x + cell_w,
                    "y0": ly0,
                    "y1": ly1,
                    "confidence": line.confidence,
                })
                cur_x += cell_w + 10.0
            return cells

        return []

    def _split_line_into_horizontal_blocks(self, line: LayoutLine, min_gap: float = 35.0) -> List[LayoutLine]:
        """Split a line into separate horizontal blocks wherever there is a large horizontal gap.
        
        For example:
        - Left block: Company name, Title, or Address
        - Right block: Invoice #, Date, Due Date, or Reference
        Gap: >= 35.0 pt.
        Returns the left block, then the right block, as separate LayoutLine pieces.
        """
        if len(line.spans) < 2:
            return [line]

        sorted_spans = sorted(line.spans, key=lambda s: s.bbox[0])
        groups: List[List[LayoutSpan]] = []
        curr_group = [sorted_spans[0]]

        for sp in sorted_spans[1:]:
            prev_x1 = max(s.bbox[2] for s in curr_group)
            gap = sp.bbox[0] - prev_x1
            if gap >= min_gap:
                groups.append(curr_group)
                curr_group = [sp]
            else:
                curr_group.append(sp)
        if curr_group:
            groups.append(curr_group)

        if len(groups) <= 1:
            return [line]

        result_lines: List[LayoutLine] = []
        for grp in groups:
            parts = []
            for s_idx, sp in enumerate(grp):
                if s_idx > 0 and sp.bbox[0] - grp[s_idx - 1].bbox[2] >= 3.0:
                    parts.append(" ")
                parts.append(sp.text)
            txt = "".join(parts).strip()
            if not txt:
                continue
            gx0 = min(s.bbox[0] for s in grp)
            gy0 = min(s.bbox[1] for s in grp)
            gx1 = max(s.bbox[2] for s in grp)
            gy1 = max(s.bbox[3] for s in grp)
            result_lines.append(LayoutLine(
                spans=grp,
                text=txt,
                bbox=(gx0, gy0, gx1, gy1),
                font_size=max(s.font_size for s in grp),
                confidence=min(s.confidence for s in grp),
                page=line.page,
                y_center=(gy0 + gy1) / 2.0,
            ))

        return result_lines or [line]

    def _verify_table_arithmetic(
        self,
        headers: List[str],
        rows: List[Dict[str, Any]],
        all_text: str,
        attached_totals: Optional[List[Dict[str, Any]]] = None,
    ) -> Tuple[List[Dict[str, Any]], float]:
        """Check arithmetic: quantity * price = amount, and column sum = total with plain notes if differing."""
        arithmetic_checks = []
        confidence_boost = 0.0

        for r_idx, r in enumerate(rows):
            cells = r.get("cells", {})
            num_cells = {}
            for h, val in cells.items():
                clean_v = re.sub(r"[^\d.-]", "", str(val))
                try:
                    if clean_v and clean_v not in ["-", "."]:
                        num_cells[h] = float(clean_v)
                except ValueError:
                    pass

            cols = list(num_cells.keys())
            matched_product = False
            for i in range(len(cols)):
                for j in range(len(cols)):
                    if i != j:
                        for k in range(len(cols)):
                            if k != i and k != j:
                                v_i = num_cells[cols[i]]
                                v_j = num_cells[cols[j]]
                                v_k = num_cells[cols[k]]
                                if v_i > 0 and v_j > 0 and v_k > 0:
                                    expected = round(v_i * v_j, 2)
                                    if abs(expected - v_k) <= 0.05:
                                        formula_str = f"{v_i:g} * {v_j:g} = {v_k:.2f}"
                                        arithmetic_checks.append({
                                            "row_index": r_idx,
                                            "type": "product",
                                            "formula": formula_str,
                                            "message": formula_str,
                                            "status": "verified",
                                            "valid": True,
                                        })
                                        r["arithmetic_valid"] = True
                                        matched_product = True
                                        confidence_boost = max(confidence_boost, 0.05)
                                        break
                        if matched_product:
                            break
                if matched_product:
                    break

        # Check numeric column sums and compare with stated totals
        for col_name in headers:
            vals = []
            for r in rows:
                clean_v = re.sub(r"[^\d.-]", "", str(r.get("cells", {}).get(col_name, "")))
                try:
                    if clean_v and clean_v not in ["-", "."]:
                        vals.append(float(clean_v))
                except ValueError:
                    pass

            if vals and len(vals) >= 1:
                calc_sum = round(sum(vals), 2)
                declared_total: Optional[float] = None
                matched_label: str = ""

                # Look for matching declared total in attached_totals
                if attached_totals:
                    for tot in attached_totals:
                        t_lbl = tot.get("label", "").lower()
                        t_val_str = re.sub(r"[^\d.-]", "", str(tot.get("value", "")))
                        try:
                            if t_val_str and t_val_str not in ["-", "."]:
                                t_val = float(t_val_str)
                                is_matching_col = (
                                    (col_name.lower() in t_lbl) or
                                    (t_lbl in col_name.lower()) or
                                    any(k in t_lbl for k in ["total", "subtotal", "sum", "balance", "amount"])
                                )
                                if is_matching_col:
                                    declared_total = t_val
                                    matched_label = tot.get("label", "Total")
                                    break
                        except ValueError:
                            pass

                if declared_total is not None:
                    if abs(calc_sum - declared_total) <= 0.05:
                        formula_str = f"Sum({col_name}) = {declared_total:,.2f}"
                        arithmetic_checks.append({
                            "type": "sum",
                            "column": col_name,
                            "calculated": calc_sum,
                            "declared": declared_total,
                            "formula": formula_str,
                            "message": f"Sum of {col_name} ({calc_sum:,.2f}) matches total ({declared_total:,.2f})",
                            "status": "verified",
                            "matches_total": True,
                            "valid": True,
                        })
                        confidence_boost = max(confidence_boost, 0.05)
                    else:
                        formula_str = f"Sum({col_name}) != {declared_total:,.2f}"
                        arithmetic_checks.append({
                            "type": "sum",
                            "column": col_name,
                            "calculated": calc_sum,
                            "declared": declared_total,
                            "formula": formula_str,
                            "message": f"Note: Sum of {col_name} ({calc_sum:,.2f}) differs from stated total ({declared_total:,.2f})",
                            "status": "mismatch",
                            "matches_total": False,
                            "valid": False,
                        })
                else:
                    sum_str_2dec = f"{calc_sum:.2f}"
                    sum_str_commas = f"{calc_sum:,.2f}"
                    if sum_str_2dec in all_text or sum_str_commas in all_text:
                        formula_str = f"Sum({col_name}) = {sum_str_commas}"
                        arithmetic_checks.append({
                            "type": "sum",
                            "column": col_name,
                            "calculated": calc_sum,
                            "formula": formula_str,
                            "message": formula_str,
                            "status": "verified",
                            "matches_total": True,
                            "valid": True,
                        })
                        confidence_boost = max(confidence_boost, 0.05)

        return arithmetic_checks, confidence_boost

    def _detect_tables_on_pages(
        self,
        blocks: List[LayoutBlock],
        page_count: int,
        page_dims: Dict[int, Tuple[float, float]],
        all_text: str,
    ) -> Tuple[List[Dict[str, Any]], Set[str], List[Dict[str, Any]]]:
        """Detect tables by layout: aligned columns across consecutive lines."""
        tables: List[Dict[str, Any]] = []
        table_lines_text: Set[str] = set()
        compat_table_rows: List[Dict[str, Any]] = []

        for p in range(1, page_count + 1):
            pw, ph = page_dims.get(p, (595.0, 842.0))
            page_lines = [l for b in blocks if b.page == p for l in b.lines]
            page_lines.sort(key=lambda l: l.y_center)

            if len(page_lines) < 2:
                continue

            line_cells: List[Tuple[LayoutLine, List[Dict[str, Any]]]] = []
            for l in page_lines:
                c = self._split_line_into_cells(l)
                line_cells.append((l, c))

            i = 0
            t_counter = 1
            while i < len(line_cells):
                l_curr, cells_curr = line_cells[i]
                is_totals_row = any(l_curr.text.strip().lower().startswith(p) for p in ["subtotal", "total due", "tax", "balance due", "amount due", "amount paid", "total:"])
                has_colons = ":" in l_curr.text and len(cells_curr) <= 2
                has_numbers_in_header = any(re.search(r"^[-+]?[\$€£¥]?[-+]?\d+[.,]?\d*$", c["text"].strip()) for c in cells_curr)

                if len(cells_curr) >= 2 and not is_totals_row and not has_colons and not has_numbers_in_header:
                    candidate_table_lines = [(l_curr, cells_curr)]
                    j = i + 1
                    header_cols = [c["x0"] for c in cells_curr]

                    while j < len(line_cells):
                        l_next, cells_next = line_cells[j]
                        if any(l_next.text.strip().lower().startswith(p) for p in ["subtotal", "total due", "tax (", "balance due", "amount due", "amount paid", "thank you"]):
                            break
                        if ":" in l_next.text and len(cells_next) <= 2:
                            break

                        if len(cells_next) >= 2:
                            prev_l, _ = candidate_table_lines[-1]
                            v_dist = l_next.y_center - prev_l.y_center
                            if v_dist > 45.0:
                                break

                            aligned_count = 0
                            for cn in cells_next:
                                if any(abs(cn["x0"] - hc) <= 45.0 for hc in header_cols):
                                    aligned_count += 1

                            if aligned_count >= max(1, len(cells_next) - 1):
                                candidate_table_lines.append((l_next, cells_next))
                                j += 1
                            else:
                                break
                        else:
                            break

                    # Table logic: at least 2 data rows with consistent column positions and a header row (>= 3 lines)
                    if len(candidate_table_lines) >= 3:
                        hdr_line, hdr_cells = candidate_table_lines[0]
                        data_lines = candidate_table_lines[1:]

                        headers = []
                        for idx, c in enumerate(hdr_cells):
                            clean_h = re.sub(r"[:\-=]+$", "", c["text"]).strip()
                            headers.append(clean_h or f"Column_{idx + 1}")

                        num_cols = len(headers)

                        # Derive spatial column boundaries from header cell positions
                        col_bounds: List[Tuple[float, float]] = []
                        for k in range(num_cols):
                            c_curr = hdr_cells[k]
                            if k == 0:
                                left_b = 0.0
                            else:
                                c_prev = hdr_cells[k - 1]
                                left_b = (c_prev["x1"] + c_curr["x0"]) / 2.0

                            if k == num_cols - 1:
                                right_b = pw
                            else:
                                c_next = hdr_cells[k + 1]
                                right_b = (c_curr["x1"] + c_next["x0"]) / 2.0
                            col_bounds.append((left_b, right_b))

                        rows = []
                        total_filled_cells = 0
                        words_found_in_table = []

                        for r_idx, (d_line, d_cells) in enumerate(data_lines):
                            row_dict = {h: "" for h in headers}

                            # Assign every word in data line to a column by its horizontal position (x)
                            if d_line.spans:
                                col_spans: Dict[int, List[LayoutSpan]] = {k: [] for k in range(num_cols)}
                                for sp in d_line.spans:
                                    words_found_in_table.append(sp.text)
                                    sp_cx = (sp.bbox[0] + sp.bbox[2]) / 2.0

                                    best_k = 0
                                    for k, (lb, rb) in enumerate(col_bounds):
                                        if lb <= sp_cx < rb:
                                            best_k = k
                                            break
                                    else:
                                        # Fallback to nearest column center
                                        min_dist = float("inf")
                                        for k, c in enumerate(hdr_cells):
                                            c_cx = (c["x0"] + c["x1"]) / 2.0
                                            dist = abs(sp_cx - c_cx)
                                            if dist < min_dist:
                                                min_dist = dist
                                                best_k = k
                                    col_spans[best_k].append(sp)

                                for k in range(num_cols):
                                    if col_spans[k]:
                                        col_spans[k].sort(key=lambda s: s.bbox[0])
                                        cell_txt = " ".join(s.text for s in col_spans[k]).strip()
                                        row_dict[headers[k]] = cell_txt
                                        if cell_txt:
                                            total_filled_cells += 1
                            else:
                                for c in d_cells:
                                    words_found_in_table.append(c["text"])
                                    c_cx = (c["x0"] + c["x1"]) / 2.0
                                    best_k = 0
                                    for k, (lb, rb) in enumerate(col_bounds):
                                        if lb <= c_cx < rb:
                                            best_k = k
                                            break
                                    row_dict[headers[best_k]] = c["text"]
                                    if c["text"]:
                                        total_filled_cells += 1

                            rx0 = d_line.bbox[0]
                            ry0 = d_line.bbox[1]
                            rx1 = d_line.bbox[2]
                            ry1 = d_line.bbox[3]
                            r_bbox = self._normalize_bbox((rx0, ry0, rx1, ry1), pw, ph)

                            row_obj = {
                                "id": f"row_{p}_{t_counter}_{r_idx + 1}",
                                "row_index": r_idx,
                                "cells": row_dict,
                                "bbox": r_bbox,
                                "confidence": round(d_line.confidence, 4),
                            }
                            rows.append(row_obj)
                            compat_table_rows.append({
                                "cells": [row_dict.get(h, "") for h in headers],
                                "confidence": round(d_line.confidence, 4),
                                "page": p,
                                "bbox": r_bbox,
                            })

                        tx0 = min(c[0].bbox[0] for c in candidate_table_lines)
                        ty0 = min(c[0].bbox[1] for c in candidate_table_lines)
                        tx1 = max(c[0].bbox[2] for c in candidate_table_lines)
                        ty1 = max(c[0].bbox[3] for c in candidate_table_lines)
                        t_bbox = self._normalize_bbox((tx0, ty0, tx1, ty1), pw, ph)

                        # Detect totals that sit under or beside the table
                        attached_totals = []
                        k = j
                        while k < len(line_cells):
                            l_tot, cells_tot = line_cells[k]
                            if (l_tot.y_center - ty1) > 90.0:
                                break
                            tot_t = l_tot.text.strip()
                            if any(tot_t.lower().startswith(p) for p in ["subtotal", "tax", "total", "balance due", "amount due", "amount paid", "discount", "grand total", "net total", "sum:"]):
                                p_parts = [p.strip() for p in re.split(r":|\s{2,}|\t", tot_t) if p.strip()]
                                t_lbl = p_parts[0] if len(p_parts) >= 2 else "Total"
                                t_val = p_parts[-1] if len(p_parts) >= 2 else tot_t
                                attached_totals.append({
                                    "label": t_lbl,
                                    "value": t_val,
                                    "raw_text": tot_t,
                                    "bbox": self._normalize_bbox(l_tot.bbox, pw, ph),
                                    "confidence": round(l_tot.confidence, 4),
                                    "page": p,
                                })
                                table_lines_text.add(tot_t)
                                k += 1
                            else:
                                break

                        arithmetic_checks, _ = self._verify_table_arithmetic(headers, rows, all_text, attached_totals)

                        # If cell filling fails completely while words were present, do not return empty grid
                        filling_failed = (total_filled_cells == 0 and len(words_found_in_table) > 0)
                        filling_status = "failed" if filling_failed else "success"
                        fail_msg = f"Table could not be filled. Words found: {', '.join(words_found_in_table[:25])}" if filling_failed else ""

                        tables.append({
                            "id": f"tbl_{p}_{t_counter}",
                            "page": p,
                            "headers": headers,
                            "rows": [] if filling_failed else rows,
                            "bbox": t_bbox,
                            "arithmetic_checks": arithmetic_checks,
                            "totals": attached_totals,
                            "filling_status": filling_status,
                            "message": fail_msg,
                        })

                        for tl, _ in candidate_table_lines:
                            table_lines_text.add(tl.text.strip())

                        t_counter += 1
                        i = k if attached_totals else j
                        continue

                i += 1

        return tables, table_lines_text, compat_table_rows

    def _extract_same_line_pairs(self, line: LayoutLine, pw: float, ph: float) -> List[Tuple[str, str, float, List[float], str]]:
        """Pair a line when it genuinely has one or more label: value pairs on the same line,
        or two aligned columns. Handles multiple pairs per line and blank fill-in lines."""
        text = line.text.strip()
        if not text:
            return []

        lowest_conf = min(s.confidence for s in line.spans) if line.spans else getattr(line, 'confidence', 0.95)
        bbox = self._normalize_bbox(line.bbox, pw, ph)

        # 1. Multiple or single colon pairs on one line: e.g. "Label1: Val1   Label2: Val2" or "Name: ____  Date: 2026-11-20"
        # Never split on plain spaces, dashes, or list numbers!
        matches = list(re.finditer(r'(?:^|[\s|,;]+)(?P<label>[A-Za-z0-9#\s/&.\'()-]{1,40}):\s*', text))
        valid_matches = []
        for idx, m in enumerate(matches):
            lbl_cand = m.group('label').strip().strip('|,; ')
            # Filter URLs
            if lbl_cand.lower() in ['http', 'https']:
                continue
            # Filter times like 10:30
            if re.search(r'\b\d{1,2}$', lbl_cand):
                val_start = m.end()
                if re.match(r'^\d{2}\b', text[val_start:]):
                    continue
            valid_matches.append((m, lbl_cand))

        if valid_matches:
            results = []
            for idx, (m, lbl) in enumerate(valid_matches):
                val_start = m.end()
                if idx + 1 < len(valid_matches):
                    val_end = valid_matches[idx + 1][0].start()
                    val_raw = text[val_start:val_end].strip()
                else:
                    val_raw = text[val_start:].strip()

                val_clean = val_raw.strip('|,; ')
                # If value is composed entirely of underscores, dots, or dashes, it is a blank fill-in line!
                # Report a blank line as empty rather than merging it into the next value.
                if re.match(r'^[_.\-—–\s]+$', val_clean) or not val_clean:
                    val_final = ""
                else:
                    val_final = val_clean

                # Check for signature keywords:
                # "A signature line that is blank must be reported as 'Signature missing'."
                lbl_low = lbl.lower()
                is_sig = any(k in lbl_low for k in ["signature", "signed by", "sign here", "signatory", "authorized signature"])
                if is_sig:
                    if not val_final:
                        val_final = "Signature missing"

                lbl = lbl.rstrip(":").strip()
                if lbl and (val_final != "" or is_sig or len(valid_matches) > 1):
                    clean_lbl = lbl.strip(" :.-")
                    clean_val = val_final.strip(" :.-") if val_final != "Signature missing" else val_final
                    if clean_lbl:
                        results.append((clean_lbl, clean_val, lowest_conf, bbox, text))

            if results:
                return results

        # 2. Spans separated by genuine wide horizontal column gap (>= 35.0 pt)
        if len(line.spans) >= 2:
            max_gap = 0.0
            split_idx = -1
            for sp_i in range(len(line.spans) - 1):
                gap = line.spans[sp_i + 1].bbox[0] - line.spans[sp_i].bbox[2]
                if gap > max_gap:
                    max_gap = gap
                    split_idx = sp_i
            # Wide tabular gap >= 35.0 pt and left side is 1-5 words
            if max_gap >= 35.0 and split_idx >= 0:
                left_txt = " ".join(s.text for s in line.spans[:split_idx + 1]).strip().rstrip(":")
                right_txt = " ".join(s.text for s in line.spans[split_idx + 1:]).strip()
                if left_txt and right_txt and 1 <= len(left_txt.split()) <= 5:
                    clean_l = left_txt.strip(" :.-")
                    clean_r = right_txt.strip(" :.-")
                    if clean_l and clean_r:
                        return [(clean_l, clean_r, lowest_conf, bbox, text)]

        return []

    def _build_extraction_output(
        self,
        blocks: List[LayoutBlock],
        is_digital: bool,
        page_count: int,
        page_conditions: List[Dict[str, Any]],
        page_dims: Dict[int, Tuple[float, float]],
        page_regions: Optional[List[PageRegion]] = None,
    ) -> ExtractionOutput:
        page_regions = page_regions or []
        pages_text: Dict[int, str] = {}
        full_text_list: List[str] = []
        for p in range(1, page_count + 1):
            p_blocks = [b for b in blocks if b.page == p and b.block_role not in ["decoration"]]
            p_text = "\n".join(b.text for b in p_blocks)
            pages_text[p] = p_text
            if p_text:
                full_text_list.append(p_text)
        full_text = "\n\n".join(full_text_list)

        title_block = None
        dates: List[Dict[str, Any]] = []
        seen_dates = set()
        fields: List[Dict[str, Any]] = []

        # 1. Layout-Aware Table Detection (tables never turned into loose fields or label/value pairs)
        tables, table_lines_text, compat_table_rows = self._detect_tables_on_pages(blocks, page_count, page_dims, full_text)

        pw1, ph1 = page_dims.get(1, (595.0, 842.0))

        # 2. Find title block from headline blocks on page 1
        for b in blocks:
            if b.page == 1 and b.block_role == "headline" and len(b.text.strip()) >= 3 and b.text.strip() not in table_lines_text:
                title_block = {
                    "text": b.text.strip(),
                    "confidence": round(b.confidence, 4),
                    "page": 1,
                    "bbox": self._normalize_bbox(b.bbox, pw1, ph1),
                }
                break

        # 3. Extract dates
        for b in blocks:
            pw, ph = page_dims.get(b.page, (595.0, 842.0))
            for match in DATE_REGEX.finditer(b.text):
                d_str = match.group(0).strip()
                if d_str not in seen_dates:
                    seen_dates.add(d_str)
                    dates.append({
                        "date": d_str,
                        "page": b.page,
                        "confidence": round(b.confidence, 4),
                        "bbox": self._normalize_bbox(b.bbox, pw, ph),
                    })

        # 4. Candidate Details Extraction in Strict Top-to-Bottom Page Reading Order
        extracted_groundings: Set[str] = set()
        extracted_groundings.update(table_lines_text)

        # Suppress headers, footers, watermarks from body fields
        for r in page_regions:
            if r.structure_type in ["header_footer", "watermark", "footnote"]:
                extracted_groundings.add(r.text.strip())
                for line in r.text.splitlines():
                    extracted_groundings.add(line.strip())

        order_counter = 1
        current_section = "Overview"

        # Regex patterns for lists
        NUMBERED_ITEM_RE = re.compile(r"^(\(?\d+[\.\)]|\(?[a-zA-Z][\.\)]|\(?[ivxIVX]+[\.\)])\s+")
        BULLET_ITEM_RE = re.compile(r"^([•\-\*–—▪►\+]|--)\s+")
        NUMBERED_HEADING_RE = re.compile(r"^\d+(\.\d+)*\s+[A-Za-z][A-Za-z0-9\s/&'-]{1,45}$")
        INTERNAL_PAIR_RE = re.compile(r"^(([•\-\*–—▪►\+]|--|\(?\d+[\.\)]|\(?[a-zA-Z][\.\)]|\(?[ivxIVX]+[\.\)])\s+[^:\n]{1,35}):\s+(.+)$")

        for p_num in range(1, page_count + 1):
            pw, ph = page_dims.get(p_num, (595.0, 842.0))
            
            # 1. Collect all non-table, non-suppressed lines for this page
            p_lines: List[LayoutLine] = []
            for b in blocks:
                if b.page != p_num or b.block_role in ["decoration", "footer"]:
                    continue
                for line in b.lines:
                    t_cl = line.text.strip()
                    if not t_cl or t_cl in table_lines_text or any(t_cl in t_txt for t_txt in table_lines_text):
                        continue
                    if t_cl in extracted_groundings:
                        continue
                    # Requirement A: Split a line into separate blocks wherever there is a large horizontal gap (>= 35.0 pt).
                    # Read the left block, then the right block, as separate pieces!
                    split_blocks = self._split_line_into_horizontal_blocks(line, min_gap=35.0)
                    for blk_line in split_blocks:
                        p_lines.append(blk_line)

            # Sort lines strictly top-to-bottom, then left-to-right (left block then right block)
            p_lines.sort(key=lambda l: (round(l.bbox[1] / 6.0) * 6.0, l.bbox[0]))

            # Compute median font size for page
            font_sizes = [l.font_size for l in p_lines if l.font_size > 0]
            med_fs = float(np.median(font_sizes)) if font_sizes else 10.0

            # 2. Collect non-text regions for this page (checkboxes, signatures, barcodes, table totals)
            p_extras: List[Dict[str, Any]] = []

            # Table attached totals
            for tbl in tables:
                if tbl.get("page") == p_num:
                    for tot in tbl.get("totals", []):
                        p_extras.append({
                            "type": "table_total",
                            "y": tot.get("bbox", [0, 0, 0, 0])[0],
                            "data": tot,
                            "table_id": tbl.get("id"),
                        })

            # Checkboxes, signatures, barcodes
            for r in page_regions:
                if r.page == p_num and r.structure_type in ["checkbox_group", "signature_stamp", "barcode_qr"]:
                    p_extras.append({
                        "type": r.structure_type,
                        "y": r.bbox[0] if r.bbox else 0,
                        "region": r,
                    })

            # 3. Process lines and extras in vertical order
            expecting_signoff_sender = False
            for line in p_lines:
                line_clean = line.text.strip()
                if not line_clean:
                    continue

                alnum_count = sum(1 for c in line_clean if c.isalnum())
                if alnum_count < 2 or (len(line_clean) > 3 and alnum_count / len(line_clean) < 0.25):
                    continue
                if getattr(line, "confidence", 1.0) < 0.35 and alnum_count < 4:
                    continue

                bbox = self._normalize_bbox(line.bbox, pw, ph)

                if expecting_signoff_sender:
                    sender_clean = re.sub(r"[\s:;.,\-_]+$", "", line_clean).strip()
                    if sender_clean and len(sender_clean.split()) <= 6:
                        fields.append(self._create_detail_dict(
                            label="Sender",
                            value=sender_clean,
                            value_confidence=line.confidence,
                            label_confidence=0.98,
                            page=line.page,
                            bbox=bbox,
                            source="document",
                            reason="Sender name following sign-off",
                            structure_type="label_value_pair",
                            structure_group="fields",
                            structure_confidence=0.98,
                            section=current_section,
                            reading_order=order_counter,
                            hint="",
                            grounding_text=line_clean,
                        ))
                        extracted_groundings.add(line_clean)
                        order_counter += 1
                        expecting_signoff_sender = False
                        continue
                    expecting_signoff_sender = False

                # Check A: Section Heading / Title / Entity Name
                is_bold = any(getattr(s, "is_bold", False) for s in line.spans) if line.spans else False
                is_company = any(kw in line_clean.lower() for kw in ["inc", "ltd", "corp", "llc", "gmbh", "company", "associates", "group", "solutions", "services", "hospital", "clinic", "university", "department"])
                is_head = (
                    (line.font_size >= 12.5 or line.font_size > (med_fs * 1.15)) or
                    is_bold or
                    bool(NUMBERED_HEADING_RE.match(line_clean)) or
                    (1 <= len(line_clean.split()) <= 6 and line_clean.isupper() and alnum_count >= 3) or
                    (line.bbox[1] < 180 and is_company and len(line_clean.split()) <= 6)
                )

                if is_head and not NUMBERED_ITEM_RE.match(line_clean) and not BULLET_ITEM_RE.match(line_clean) and ":" not in line_clean:
                    current_section = line_clean.rstrip(":")
                    plain_lbl = "Company Name" if is_company else ("Title" if line.bbox[1] < 180 else "Heading")
                    fields.append(self._create_detail_dict(
                        label=plain_lbl,
                        value=line_clean,
                        value_confidence=line.confidence,
                        label_confidence=0.98,
                        page=line.page,
                        bbox=bbox,
                        source="document",
                        reason="Section heading or title",
                        structure_type="section_heading",
                        structure_group="fields",
                        structure_confidence=0.98,
                        section=current_section,
                        reading_order=order_counter,
                        hint="",
                        grounding_text=line_clean,
                    ))
                    extracted_groundings.add(line_clean)
                    order_counter += 1
                    continue

                # Check B: List Item (Numbered or Bulleted)
                is_numbered = bool(NUMBERED_ITEM_RE.match(line_clean))
                is_bullet = bool(BULLET_ITEM_RE.match(line_clean))

                if is_numbered or is_bullet:
                    # Check internal name: text pair inside bullet
                    int_pair = INTERNAL_PAIR_RE.match(line_clean)
                    if int_pair:
                        p_lbl = int_pair.group(1).strip()
                        p_val = int_pair.group(3).strip()
                        fields.append(self._create_detail_dict(
                            label=p_lbl,
                            value=p_val,
                            value_confidence=line.confidence,
                            label_confidence=0.98,
                            page=line.page,
                            bbox=bbox,
                            source="document",
                            reason="List item with internal label-value pair",
                            structure_type="list_pair",
                            structure_group="lists",
                            structure_confidence=0.98,
                            section=current_section,
                            reading_order=order_counter,
                            hint="",
                            grounding_text=line_clean,
                        ))
                    else:
                        item_label = "Action Item" if any(w in line_clean.lower() for w in ["finalize", "approve", "review", "deliver", "deploy", "todo", "action"]) else "Item"
                        fields.append(self._create_detail_dict(
                            label=item_label,
                            value=line_clean,
                            value_confidence=line.confidence,
                            label_confidence=0.98,
                            page=line.page,
                            bbox=bbox,
                            source="document",
                            reason="Structured list item",
                            structure_type="list_item",
                            structure_group="lists",
                            structure_confidence=0.98,
                            section=current_section,
                            reading_order=order_counter,
                            hint="",
                            grounding_text=line_clean,
                        ))
                    extracted_groundings.add(line_clean)
                    order_counter += 1
                    continue

                # Check C: Genuine Label-Value Pair (Colon or Aligned Table Columns)
                pairs = self._extract_same_line_pairs(line, pw, ph)
                if pairs:
                    for p_lbl, p_val, p_conf, p_bbox, p_grounding in pairs:
                        is_sig = any(k in p_lbl.lower() for k in ["signature", "signed by", "sign here", "signatory"])
                        is_inferred = is_sig and p_val != "Signature missing"
                        reason_txt = "Label and value pair on same line"
                        if is_sig and p_val == "Signature missing":
                            reason_txt = "Signature line is blank on document"
                        elif is_inferred:
                            reason_txt = "Inferred from printed name; no ink or digital signature verified"

                        fields.append(self._create_detail_dict(
                            label=p_lbl,
                            value=p_val,
                            value_confidence=p_conf,
                            label_confidence=0.98,
                            page=line.page,
                            bbox=p_bbox,
                            source="document",
                            reason=reason_txt,
                            structure_type="label_value_pair",
                            structure_group="fields",
                            structure_confidence=0.98,
                            section=current_section,
                            reading_order=order_counter,
                            hint="",
                            grounding_text=p_grounding,
                            is_inferred=is_inferred,
                        ))
                        order_counter += 1
                    extracted_groundings.add(line_clean)
                    continue

                # Check D: Sign-off / Closing lines (Requirement 3: Never company name)
                sign_off_match = re.match(
                    r"^(?:sincerely|best regards|warm regards|with regards|regards|yours truly|yours faithfully|yours sincerely|cheers|respectfully|thanking you|thanks and regards|warmly|cordially)[\s,:]*(.*)$",
                    line_clean,
                    re.IGNORECASE
                )
                if sign_off_match:
                    after_so = sign_off_match.group(1).strip().strip(",.- ")
                    if after_so:
                        fields.append(self._create_detail_dict(
                            label="Sender",
                            value=after_so,
                            value_confidence=line.confidence,
                            label_confidence=0.98,
                            page=line.page,
                            bbox=bbox,
                            source="document",
                            reason="Sender sign-off name",
                            structure_type="label_value_pair",
                            structure_group="fields",
                            structure_confidence=0.98,
                            section=current_section,
                            reading_order=order_counter,
                            hint="",
                            grounding_text=line_clean,
                        ))
                        extracted_groundings.add(line_clean)
                        order_counter += 1
                    else:
                        expecting_signoff_sender = True
                        extracted_groundings.add(line_clean)
                    continue

                # Check E: Clause and Entity processing
                # Requirement 4: Split Parties, Fees, Periods, and Emails in clauses FIRST
                party_match = re.search(
                    r"(?:by and between|between|among)\s+(?:the\s+)?([A-Z0-9][A-Za-z0-9\s,&.\-–—]+?)(?:\s*\([\"']?(?:First Party|Disclosing Party|Party A|Landlord|Employer|Client|Seller|Company)[\"']?\))?\s+(?:and|&)\s+(?:the\s+)?([A-Z0-9][A-Za-z0-9\s,&.\-–—]+?)(?:\s*\([\"']?(?:Second Party|Receiving Party|Party B|Tenant|Employee|Contractor|Buyer)[\"']?\))?(?:[.,;]|\s+dated|\s+effective|\s+hereby|\s+agree|\s+for\s|\n|$)",
                    line_clean,
                    re.IGNORECASE
                )
                clause_matched = False
                if party_match:
                    p1 = re.sub(r"[\s:;.,\-_]+$", "", party_match.group(1).strip())
                    p2 = re.sub(r"[\s:;.,\-_]+$", "", party_match.group(2).strip())
                    if 1 <= len(p1.split()) <= 8 and 1 <= len(p2.split()) <= 8:
                        fields.append(self._create_detail_dict(
                            label="First Party",
                            value=p1,
                            value_confidence=line.confidence,
                            label_confidence=0.98,
                            page=line.page,
                            bbox=bbox,
                            source="document",
                            reason="First party in agreement clause",
                            structure_type="label_value_pair",
                            structure_group="fields",
                            structure_confidence=0.98,
                            section=current_section,
                            reading_order=order_counter,
                            hint="",
                            grounding_text=party_match.group(0),
                        ))
                        order_counter += 1
                        fields.append(self._create_detail_dict(
                            label="Second Party",
                            value=p2,
                            value_confidence=line.confidence,
                            label_confidence=0.98,
                            page=line.page,
                            bbox=bbox,
                            source="document",
                            reason="Second party in agreement clause",
                            structure_type="label_value_pair",
                            structure_group="fields",
                            structure_confidence=0.98,
                            section=current_section,
                            reading_order=order_counter,
                            hint="",
                            grounding_text=party_match.group(0),
                        ))
                        order_counter += 1
                        clause_matched = True

                fee_match = re.search(
                    r"\b(?:fee|rent|compensation|payment|rate|deposit|retainer|charges?)\s+(?:of|is|shall be)?\s*([$€£₹]\s*\d{1,3}(?:,\d{3})*(?:\.\d{2})?(?:\s*(?:per\s+(?:month|year|annum|hour|day)|\/\s*(?:mo|yr|hr)|USD|EUR|GBP|INR))?|\d{1,3}(?:,\d{3})*(?:\.\d{2})?\s*(?:USD|EUR|GBP|INR))\b",
                    line_clean,
                    re.IGNORECASE
                )
                if fee_match:
                    f_val = fee_match.group(1).strip().strip(",. ")
                    fields.append(self._create_detail_dict(
                        label="Fee",
                        value=f_val,
                        value_confidence=line.confidence,
                        label_confidence=0.98,
                        page=line.page,
                        bbox=bbox,
                        source="document",
                        reason="Fee specified in contract clause",
                        structure_type="label_value_pair",
                        structure_group="fields",
                        structure_confidence=0.98,
                        section=current_section,
                        reading_order=order_counter,
                        hint="",
                        grounding_text=fee_match.group(0),
                    ))
                    order_counter += 1
                    clause_matched = True

                period_match = re.search(
                    r"\b(?:term|period|duration)\s+(?:of|is|shall be)?\s*(\d+\s*(?:days?|weeks?|months?|years?)|from\s+[A-Za-z0-9\s,]+\s+to\s+[A-Za-z0-9\s,]+)\b",
                    line_clean,
                    re.IGNORECASE
                )
                if period_match:
                    p_val = period_match.group(1).strip().strip(",. ")
                    fields.append(self._create_detail_dict(
                        label="Period",
                        value=p_val,
                        value_confidence=line.confidence,
                        label_confidence=0.98,
                        page=line.page,
                        bbox=bbox,
                        source="document",
                        reason="Period or duration specified in contract clause",
                        structure_type="label_value_pair",
                        structure_group="fields",
                        structure_confidence=0.98,
                        section=current_section,
                        reading_order=order_counter,
                        hint="",
                        grounding_text=period_match.group(0),
                    ))
                    order_counter += 1
                    clause_matched = True

                for em_match in re.finditer(r"\b([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})\b", line_clean):
                    e_val = em_match.group(1).strip()
                    fields.append(self._create_detail_dict(
                        label="Email",
                        value=e_val,
                        value_confidence=line.confidence,
                        label_confidence=0.98,
                        page=line.page,
                        bbox=bbox,
                        source="document",
                        reason="Email address in clause",
                        structure_type="label_value_pair",
                        structure_group="fields",
                        structure_confidence=0.98,
                        section=current_section,
                        reading_order=order_counter,
                        hint="",
                        grounding_text=e_val,
                    ))
                    order_counter += 1
                    clause_matched = True

                if clause_matched:
                    extracted_groundings.add(line_clean)
                    continue

                # Short unlabelled entity or company name block
                is_short_block = len(line_clean.split()) <= 6
                if is_short_block or (is_company and len(line_clean.split()) <= 6):
                    plain_label = "Company Name" if is_company else ("Title" if line.bbox[1] < 180 else "Name")
                    fields.append(self._create_detail_dict(
                        label=plain_label,
                        value=line_clean,
                        value_confidence=line.confidence,
                        label_confidence=0.95,
                        page=line.page,
                        bbox=bbox,
                        source="document",
                        reason="Unlabelled entity or title block",
                        structure_type="label_value_pair",
                        structure_group="fields",
                        structure_confidence=0.95,
                        section=current_section,
                        reading_order=order_counter,
                        hint="",
                        grounding_text=line_clean,
                    ))
                    order_counter += 1

                extracted_groundings.add(line_clean)
                order_counter += 1

            # Process any non-text extras for this page
            for extra in p_extras:
                ex_type = extra["type"]
                if ex_type == "table_total":
                    tot = extra["data"]
                    fields.append(self._create_detail_dict(
                        label=tot["label"],
                        value=tot["value"],
                        value_confidence=tot.get("confidence", 0.98),
                        label_confidence=0.98,
                        page=p_num,
                        bbox=tot.get("bbox"),
                        source="document",
                        reason="Attached total beneath table grid",
                        structure_type="label_value_pair",
                        structure_group="tables",
                        structure_confidence=0.98,
                        region_id=extra.get("table_id"),
                        section=current_section,
                        reading_order=order_counter,
                        hint="",
                        grounding_text=tot.get("raw_text", tot["value"]),
                    ))
                    order_counter += 1
                elif ex_type == "checkbox_group":
                    r = extra["region"]
                    for opt in r.metadata.get("options", []):
                        opt_lbl = opt.get("label", "Option")
                        opt_state = opt.get("state", "empty")
                        mark_char = "X" if opt_state == "selected" else ("?" if opt_state == "unclear" else " ")
                        state_str = f"[{mark_char}] {opt_state.title()}"
                        fields.append(self._create_detail_dict(
                            label=opt_lbl,
                            value=state_str,
                            value_confidence=opt.get("confidence", 0.98),
                            label_confidence=0.98,
                            page=p_num,
                            bbox=r.bbox,
                            source="document",
                            reason=f"Form option marked {opt_state}",
                            structure_type="checkbox_group",
                            structure_group="checkboxes",
                            structure_confidence=0.98,
                            region_id=r.id,
                            section=current_section,
                            reading_order=order_counter,
                            hint="",
                            grounding_text=f"[{mark_char}] {opt_lbl}",
                        ))
                        order_counter += 1
                elif ex_type == "signature_stamp":
                    r = extra["region"]
                    sig_kind = r.metadata.get("kind", "signature").title()
                    signer = r.metadata.get("printed_signer")
                    s_date = r.metadata.get("signature_date")
                    status = r.metadata.get("status", "unknown")
                    is_digital = r.metadata.get("is_digital", False)
                    has_stroke = r.metadata.get("has_stroke", False)

                    if status == "missing" or (not signer and not is_digital and not has_stroke):
                        sig_val = "Signature missing"
                        is_inf = False
                        reas = f"{sig_kind} line is blank on document"
                    elif is_digital or has_stroke:
                        sig_val = f"{sig_kind} verified" + (f" ({signer})" if signer else "")
                        is_inf = False
                        reas = f"{sig_kind} verified via signature data"
                    elif signer:
                        sig_val = signer
                        is_inf = True
                        reas = f"Inferred from printed name; no ink or digital signature verified"
                    else:
                        sig_val = "Signature missing"
                        is_inf = False
                        reas = f"{sig_kind} line is blank on document"

                    fields.append(self._create_detail_dict(
                        label=sig_kind,
                        value=sig_val,
                        value_confidence=r.confidence,
                        label_confidence=0.95,
                        page=p_num,
                        bbox=r.bbox,
                        source="document",
                        reason=reas,
                        structure_type="signature_stamp",
                        structure_group="signatures_and_stamps",
                        structure_confidence=0.95,
                        region_id=r.id,
                        section=current_section,
                        reading_order=order_counter,
                        hint="",
                        grounding_text=r.text,
                        is_inferred=is_inf,
                    ))
                    order_counter += 1

        # 5. Filter out placeholders and fields where label is identical to value
        clean_fields = []
        for f in fields:
            if not f:
                continue
            lbl = (f.get("label") or "").strip()
            val = (f.get("value") or "").strip()
            if not val and not lbl:
                continue
            # Rule 2: A field whose value is identical to its own label is rejected
            if lbl and lbl.lower() == val.lower():
                continue
            # Rule 2: Remove placeholder fields such as generic picture or chart fields
            if lbl in ["Chart / Diagram", "Logo / Image", "Embedded Image", "Document Logo"]:
                continue
            # Rule 7: Remove suggested labels and suggestions
            f["suggested_label"] = ""
            f["alternatives"] = []
            clean_fields.append(f)
        final_fields = clean_fields

        if tables and len(final_fields) <= 2:
            existing_vals = {str(f.get("value", "")).strip() for f in final_fields}
            for tbl in tables:
                tbl_page = int(tbl.get("page", 1) or 1)
                tbl_rows = tbl.get("rows") or []
                for row_idx, row in enumerate(tbl_rows, start=1):
                    row_conf = float(row.get("confidence", 0.85) or 0.85)
                    row_bbox = row.get("bbox")
                    for h_key, cell_val in (row.get("cells") or {}).items():
                        val_s = str(cell_val or "").strip()
                        lbl_s = str(h_key or "").strip()
                        if not val_s or not lbl_s or val_s in existing_vals:
                            continue
                        final_fields.append({
                            "label": f"{lbl_s} (Row {row_idx})" if len(tbl_rows) > 1 else lbl_s,
                            "value": val_s,
                            "page": tbl_page,
                            "bbox": row_bbox,
                            "confidence": round(row_conf, 4),
                            "value_confidence": round(row_conf, 4),
                            "label_confidence": 0.9,
                            "label_origin": "document",
                            "source": "table_cell",
                            "suggested_label": "",
                            "alternatives": [],
                        })

        # Stacked above-below form pairing when a label sits directly above its value
        if blocks:
            all_lines = [
                ln
                for b in blocks
                if b.block_role not in ("table", "footer", "decoration", "headline")
                for ln in (b.lines or [])
            ]
            colon_labels = {str(f.get("label", "")).strip().lower() for f in final_fields if f.get("reason") != "Unlabelled entity or title block"}
            used_idx: Set[int] = set()
            stacked_pairs: List[Dict[str, Any]] = []
            consumed_texts: Set[str] = set()
            for idx in range(len(all_lines) - 1):
                if idx in used_idx:
                    continue
                l1, l2 = all_lines[idx], all_lines[idx + 1]
                if l1.page != l2.page:
                    continue
                t1, t2 = l1.text.strip(), l2.text.strip()
                if not t1 or not t2 or ":" in t1 or ":" in t2:
                    continue
                lbl_clean = t1.rstrip(":").strip()
                if lbl_clean.lower() in colon_labels:
                    continue
                words1 = lbl_clean.split()
                if not (1 <= len(words1) <= 4) or len(t1) > 32 or any(ch.isdigit() for ch in t1):
                    continue
                dy = float(l2.bbox[1]) - float(l1.bbox[3])
                dx = abs(float(l2.bbox[0]) - float(l1.bbox[0]))
                if -2.0 <= dy <= 48.0 and dx <= 45.0:
                    pw, ph = page_dims.get(l2.page, (595.0, 842.0))
                    conf = round(min(l1.confidence, l2.confidence), 4)
                    stacked_pairs.append({
                        "label": lbl_clean,
                        "value": t2,
                        "page": l2.page,
                        "bbox": self._normalize_bbox(l2.bbox, pw, ph),
                        "confidence": conf,
                        "value_confidence": conf,
                        "label_confidence": 0.85,
                        "label_origin": "document",
                        "source": "stacked_form",
                        "suggested_label": "",
                        "alternatives": [],
                    })
                    consumed_texts.add(t1)
                    consumed_texts.add(t2)
                    used_idx.add(idx)
                    used_idx.add(idx + 1)
            if stacked_pairs:
                final_fields = [
                    f for f in final_fields
                    if not (
                        f.get("reason") == "Unlabelled entity or title block"
                        and str(f.get("value", "")).strip() in consumed_texts
                    )
                ] + stacked_pairs

        # 6. Partition into Key Details and More Details
        key_details = final_fields[:self.max_key_details]
        more_details = final_fields[self.max_key_details:]
        for f in more_details:
            f["in_more_details"] = True
            f["is_promoted"] = False

        serialized_layout_blocks = [
            {
                "page": b.page,
                "reading_order": b.reading_order,
                "role": b.block_role,
                "text": b.text,
                "bbox": self._normalize_bbox(b.bbox, page_dims.get(b.page, (595.0, 842.0))[0], page_dims.get(b.page, (595.0, 842.0))[1]),
                "font_size": b.font_size,
                "style": b.style,
                "confidence": round(b.confidence, 4),
            }
            for b in blocks
        ]

        serialized_regions = [
            {
                "id": r.id,
                "page": r.page,
                "structure_type": r.structure_type,
                "structure_name": r.structure_name,
                "structure_group": r.structure_group,
                "confidence": r.confidence,
                "bbox": r.bbox,
                "reading_order": r.reading_order,
                "text": r.text,
                "metadata": r.metadata,
            }
            for r in page_regions
        ]

        lists_out = [r for r in serialized_regions if r["structure_group"] == "lists"]
        checkboxes_out = [r for r in serialized_regions if r["structure_group"] == "checkboxes"]
        signatures_out = [r for r in serialized_regions if r["structure_group"] == "signatures_and_stamps"]
        images_and_charts_out = [r for r in serialized_regions if r["structure_group"] == "images_and_charts"]
        codes_out = [r for r in serialized_regions if r["structure_group"] == "codes"]

        return ExtractionOutput(
            fields=final_fields,
            table_rows=compat_table_rows,
            tables=tables,
            regions=serialized_regions,
            lists=lists_out,
            checkboxes=checkboxes_out,
            signatures=signatures_out,
            images_and_charts=images_and_charts_out,
            codes=codes_out,
            text_blocks=[],
            layout_blocks=serialized_layout_blocks,
            dates=dates,
            title_block=title_block,
            full_text=full_text,
            is_digital_text=is_digital,
            page_count=page_count,
            page_conditions=page_conditions,
            pages_text=pages_text,
            key_details=key_details,
            more_details=more_details,
        )

    def _check_stacked_blocks(self, b_top: LayoutBlock, b_bot: LayoutBlock, pw: float, ph: float) -> Optional[Tuple[str, str, float, List[float], str]]:
        """Detect label on top block and value on bottom block."""
        if b_top.block_role == "table" or b_bot.block_role == "table":
            return None
        v_gap = b_bot.bbox[1] - b_top.bbox[3]
        if 0 <= v_gap <= 30.0 and abs(b_top.bbox[0] - b_bot.bbox[0]) <= 25.0:
            top_t = b_top.text.strip()
            bot_t = b_bot.text.strip()
            if ":" in top_t and len(top_t.split(":", 1)[1].strip()) > 0:
                return None
            if ":" in bot_t and len(bot_t.split(":", 1)[1].strip()) > 0:
                return None
            if 1 <= len(top_t.split()) <= 5 and not top_t.endswith("."):
                bbox = self._normalize_bbox((
                    min(b_top.bbox[0], b_bot.bbox[0]),
                    b_top.bbox[1],
                    max(b_top.bbox[2], b_bot.bbox[2]),
                    b_bot.bbox[3],
                ), pw, ph)
                conf = (b_top.confidence + b_bot.confidence) / 2.0
                norm_lbl = top_t.rstrip(":").strip()
                grounding = f"{top_t}\n{bot_t}"
                return (norm_lbl, bot_t, conf, bbox, grounding)
        return None

    def _process_candidate_pair(
        self,
        pair: Tuple[str, str, float, List[float], str],
        page: int,
        source: str,
        extracted_groundings: Set[str],
        pw: float,
        ph: float,
    ) -> List[Dict[str, Any]]:
        lbl, val, conf, bbox, grounding = pair
        if grounding in extracted_groundings:
            return []
        extracted_groundings.add(grounding)

        return [self._create_detail_dict(
            label=lbl,
            value=val,
            value_confidence=conf,
            label_confidence=0.98 if source == "document" else 0.88,
            page=page,
            bbox=bbox,
            source=source,
            grounding_text=grounding,
            suggested_label=lbl if source == "generated" else "",
            hint="",
        )]

    def _create_detail_dict(
        self,
        label: str,
        value: str,
        value_confidence: float,
        label_confidence: Optional[float],
        page: int,
        bbox: Optional[List[float]],
        source: str,
        reason: str = "",
        suggested_label: str = "",
        alternatives: Optional[List[str]] = None,
        grounding_text: str = "",
        hint: str = "",
        structure_type: str = "label_value_pair",
        structure_group: str = "fields",
        structure_confidence: float = 0.95,
        region_id: Optional[str] = None,
        section: str = "",
        reading_order: int = 0,
        is_inferred: bool = False,
    ) -> Dict[str, Any]:
        has_label = bool(label and label.strip())
        v_conf = round(float(value_confidence), 4)

        if not has_label:
            # Requirement B: A block with no label becomes a heading or a name, and it is shown with a plain label such as "Title" or "Name", never "needs label".
            if structure_type in ["section_heading", "heading", "list_item", "paragraph"]:
                l_conf = None
                overall_conf = v_conf
                hint = ""
                needs_rev = v_conf < self.review_threshold
            else:
                label = "Company Name" if any(kw in value.lower() for kw in ["inc", "ltd", "corp", "llc", "gmbh", "company"]) else "Name"
                has_label = True
                l_conf = 0.95
                overall_conf = v_conf
                hint = ""
                needs_rev = False
        else:
            l_conf = round(float(label_confidence), 4) if label_confidence is not None else (0.98 if source == "document" else 0.88)
            overall_conf = round(math.sqrt(v_conf * l_conf), 4)
            needs_rev = overall_conf < self.review_threshold

        return {
            "label": label if has_label else "",
            "original_label": label if has_label else "",
            "value": value,
            "original_value": value,
            "confidence": overall_conf,
            "value_confidence": v_conf,
            "label_confidence": l_conf,
            "structure_confidence": round(float(structure_confidence), 4),
            "structure_type": structure_type,
            "structure_group": structure_group,
            "region_id": region_id,
            "section": section,
            "reading_order": reading_order,
            "source": source,
            "page": page,
            "bbox": bbox,
            "needs_review": needs_rev,
            "reason": reason,
            "suggested_label": suggested_label,
            "alternatives": alternatives or [],
            "hint": hint,
            "grounding_span": {
                "text": grounding_text or value,
                "bbox": bbox,
                "page": page,
            },
            "is_promoted": True,
            "in_more_details": False,
            "is_inferred": is_inferred,
        }

    # -------------------------------------------------------------------------
    # 4. Split and Complete
    # -------------------------------------------------------------------------
    def _check_and_split_mixed_value(self, fld: Dict[str, Any]) -> List[Dict[str, Any]]:
        val = fld["value"]
        amt_match = re.search(r"\$?\d{1,3}(?:,\d{3})*(?:\.\d{2})", val)
        date_match = DATE_REGEX.search(val)

        if amt_match and date_match and abs(amt_match.start() - date_match.start()) >= 5:
            amt_val = amt_match.group(0)
            date_val = date_match.group(0)
            fld1 = dict(fld)
            fld1["value"] = amt_val
            fld1["label"] = "Amount"
            fld1["split_suggestion"] = {
                "original_combined": val,
                "part": 1,
            }
            fld2 = dict(fld)
            fld2["value"] = date_val
            fld2["label"] = "Date"
            fld2["split_suggestion"] = {
                "original_combined": val,
                "part": 2,
            }
            return [fld1, fld2]

        return [fld]
