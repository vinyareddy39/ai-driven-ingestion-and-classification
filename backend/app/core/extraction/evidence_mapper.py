"""Traceable evidence mapping linking extracted fields/PII back to OCR source boxes."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from app.core.interfaces import BoundingBox, OCRResult
from app.core.extraction.extraction_validator import validate_extracted_entity


def _find_matching_bbox(value: str, page: int, bboxes: List[BoundingBox]) -> Optional[BoundingBox]:
    val_clean = re.sub(r"\s+", " ", (value or "").strip()).lower()
    if not val_clean or not bboxes:
        return None
    same_page = [b for b in bboxes if int(getattr(b, "page", 1) or 1) == int(page or 1)]
    pool = same_page or bboxes

    for box in pool:
        btxt = re.sub(r"\s+", " ", (box.text or "").strip()).lower()
        if val_clean in btxt or (len(btxt) >= 4 and btxt in val_clean):
            return box

    tokens = [t for t in re.split(r"[\s,:/\-]+", val_clean) if len(t) >= 3]
    best_box: Optional[BoundingBox] = None
    best_hits = 0
    for box in pool:
        btxt = (box.text or "").lower()
        hits = sum(1 for tok in tokens if tok in btxt)
        if hits > best_hits:
            best_hits = hits
            best_box = box
    return best_box if best_hits > 0 else None


def build_evidence_record(
    entity: Dict[str, Any],
    ocr_result: Optional[OCRResult],
    document_id: str,
    ocr_provider: str = "tesseract",
    ocr_confidence: float = 0.0,
) -> Dict[str, Any]:
    val = str(entity.get("value") or "").strip()
    cat = str(entity.get("personal_category") or entity.get("category") or "Other")
    label = str(entity.get("label") or "")
    page = int(entity.get("page") or 1)
    ext_conf = float(entity.get("confidence") or 0.0)
    verification_status = str(entity.get("verification_status") or "unverified")
    validation = validate_extracted_entity(cat, label, val)

    matched_box: Optional[BoundingBox] = None
    if ocr_result and ocr_result.bounding_boxes:
        matched_box = _find_matching_bbox(val, page, ocr_result.bounding_boxes)

    bbox_coords: Optional[List[float]] = None
    source_text = str(entity.get("source_text") or "")
    box_conf = ocr_confidence
    if entity.get("bbox") and isinstance(entity["bbox"], (list, tuple)) and len(entity["bbox"]) == 4:
        bbox_coords = [float(x) for x in entity["bbox"]]
    elif matched_box is not None:
        bbox_coords = [float(matched_box.x0), float(matched_box.y0), float(matched_box.x1), float(matched_box.y1)]
        if not source_text:
            source_text = matched_box.text
        box_conf = float(matched_box.confidence or ocr_confidence)
        page = int(matched_box.page or page)

    if not source_text:
        source_text = f"{label}: {val}".strip(": ")

    return {
        "value": val,
        "original_value": str(entity.get("original_value") or val),
        "original_label": entity.get("original_label"),
        "entity_type": entity.get("entity_type"),
        "associated_person": entity.get("associated_person") or entity.get("person_group"),
        "category": cat,
        "document_id": document_id,
        "page": page,
        "source_location": entity.get("source_location") or {"page": page},
        "start": entity.get("start"),
        "end": entity.get("end"),
        "source_text": source_text,
        "bbox": bbox_coords,
        "ocr_provider": ocr_provider,
        "ocr_confidence": round(float(box_conf), 4),
        "extraction_confidence": round(ext_conf, 4),
        "detection_confidence": round(float(entity.get("detection_confidence") or ext_conf), 4),
        "classification_confidence": round(float(entity.get("classification_confidence") or ext_conf), 4),
        "gliner_confidence": round(float(entity["gliner_confidence"]), 4) if entity.get("gliner_confidence") is not None else None,
        "detection_pass": entity.get("detection_pass"),
        "validation_status": validation["validation_status"],
        "validator": validation["validator"],
        "verification_status": verification_status,
        "review": bool(entity.get("review", False)),
        "check_reason": entity.get("check_reason"),
    }


def attach_traceable_evidence(
    entities: List[Dict[str, Any]],
    ocr_result: Optional[OCRResult],
    document_id: str,
    ocr_provider: str = "tesseract",
    ocr_confidence: float = 0.0,
) -> List[Dict[str, Any]]:
    enriched: List[Dict[str, Any]] = []
    for ent in entities:
        copy_ent = dict(ent)
        ev = build_evidence_record(copy_ent, ocr_result=ocr_result, document_id=document_id, ocr_provider=ocr_provider, ocr_confidence=ocr_confidence)
        copy_ent["evidence"] = ev
        copy_ent["validation_status"] = ev["validation_status"]
        if ev["bbox"] is not None and not copy_ent.get("bbox"):
            copy_ent["bbox"] = ev["bbox"]
        copy_ent["page"] = ev["page"]
        enriched.append(copy_ent)
    return enriched
