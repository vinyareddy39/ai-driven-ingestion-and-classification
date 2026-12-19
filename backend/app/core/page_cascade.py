"""Page-kind classification, real-content file sniffing, and cost-aware OCR cascade."""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np

logger = logging.getLogger("core.page_cascade")


def detect_real_file_type(file_path: str) -> str:
    """Detect file type strictly from file header bytes (never by filename)."""
    try:
        with open(file_path, "rb") as f:
            head = f.read(32)
    except Exception:
        return "unknown"

    if head.startswith(b"%PDF-"):
        return "PDF"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "PNG"
    if head.startswith(b"\xff\xd8\xff"):
        return "JPEG"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "WEBP"
    if head.startswith((b"II*\x00", b"MM\x00*")):
        return "TIFF"
    if head.startswith(b"BM"):
        return "BMP"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "GIF"
    if head.startswith(b"PK\x03\x04"):
        return "ZIP/Office"
    if b"ftypheic" in head or b"ftypmif1" in head:
        return "HEIC"
    # Check if printable UTF-8 text
    try:
        sample = head.decode("utf-8")
        if sample and all(ch.isprintable() or ch in "\r\n\t" for ch in sample):
            return "TEXT"
    except Exception:
        pass
    return "binary"


def detect_language_from_text(text: str) -> str:
    """Lightweight script/language heuristic for extracted text."""
    clean = (text or "").strip()
    if len(clean) < 10:
        return "unknown"
    ascii_letters = sum(1 for c in clean if "a" <= c.lower() <= "z")
    non_ascii = sum(1 for c in clean if ord(c) > 127 and c.isalpha())
    if non_ascii > ascii_letters:
        return "non-latin"
    if ascii_letters >= 5:
        return "en"
    return "unknown"


def classify_visual_page_kind(
    img_bgr: np.ndarray,
    text: str = "",
    quality: Optional[Dict[str, Any]] = None,
) -> str:
    """Classify a visual page into: blank, not_a_document, table, form, photograph, handwriting, printed_plus_handwriting, or printed_scan."""
    if img_bgr is None or img_bgr.size == 0:
        return "blank"

    gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY) if img_bgr.ndim == 3 else img_bgr
    std_val = float(np.std(gray))
    mean_val = float(np.mean(gray))
    # Blank page check (uniform white/black/near-empty)
    if std_val < 5.0 or (mean_val > 251.0 and std_val < 12.0):
        return "blank"

    # Check if dark/colorful photograph with no document structure
    q = quality or {}
    blur = float(q.get("blur_score", 200.0))
    noise = float(q.get("noise_level", 0.0))
    skew = abs(float(q.get("skew_angle", 0.0)))

    # Detect grid/table lines via morphology
    _, bw = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    h, w = gray.shape[:2]
    horiz_k = cv2.getStructuringElement(cv2.MORPH_RECT, (max(20, w // 12), 1))
    vert_k = cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(20, h // 12)))
    h_lines = cv2.morphologyEx(bw, cv2.MORPH_OPEN, horiz_k)
    v_lines = cv2.morphologyEx(bw, cv2.MORPH_OPEN, vert_k)
    has_h = int(np.count_nonzero(h_lines) > w * 0.4)
    has_v = int(np.count_nonzero(v_lines) > h * 0.3)

    txt_l = (text or "").strip()
    if not txt_l and std_val > 25.0 and mean_val < 200.0 and blur < 120.0:
        return "not_a_document"

    if has_h and has_v:
        return "table"
    if "|" in txt_l or (txt_l.count("\t") >= 2):
        return "table"

    colon_lines = sum(1 for ln in txt_l.splitlines() if ":" in ln)
    if colon_lines >= 3 or "___" in txt_l or "[ ]" in txt_l:
        return "form"

    if skew >= 2.0 or noise > 22000 or mean_val < 185.0:
        return "photograph"

    return "printed_scan"


def compute_image_quality_score(quality: Dict[str, Any]) -> float:
    """Compute a normalized 0.0-1.0 image quality score from preprocessing metrics."""
    penalty = float(quality.get("confidence_penalty", 0.0) or 0.0)
    score = max(0.0, min(1.0, 1.0 - penalty))
    return round(score, 2)


def build_page_read_entry(
    page_num: int,
    real_file_type: str,
    has_text_layer: bool,
    page_kind: str,
    reader_used: str,
    quality: Optional[Dict[str, Any]] = None,
    text: str = "",
    escalated: bool = False,
    needs_review: bool = False,
) -> Dict[str, Any]:
    """Build a structured 'How this was read' record for a single page."""
    q = quality or {}
    rot = int(q.get("orientation_degrees", 0) or 0)
    tilt = round(float(q.get("skew_angle", 0.0) or 0.0), 2)
    return {
        "page": page_num,
        "real_file_type": real_file_type,
        "has_text_layer": bool(has_text_layer),
        "page_kind": page_kind,
        "reader_used": reader_used,
        "escalated": bool(escalated),
        "needs_human_review": bool(needs_review),
        "rotation_degrees": rot,
        "tilt_degrees": tilt,
        "before_after": f"Before: {rot}° rotated, {tilt}° tilt -> After: 0° upright",
        "image_quality_score": 1.0 if has_text_layer else compute_image_quality_score(q),
        "language": detect_language_from_text(text),
    }
