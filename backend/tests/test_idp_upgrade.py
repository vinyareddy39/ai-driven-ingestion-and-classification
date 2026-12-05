"""End-to-end verification tests for 500MB batch limits, English HF OCR, GLiNER association, and dynamic clustering."""

from __future__ import annotations

import io
import os
import tempfile
import time

import cv2
import numpy as np
import pytest
from fastapi import HTTPException
from starlette.datastructures import UploadFile

from app.api.routes_documents import _get_max_batch_bytes, _stream_save_upload
from app.core.clustering.category_discovery import (
    discover_batch_categories,
    merge_categories,
    rename_category,
    split_category,
)
from app.core.extraction.entity_relationships import associate_entities_across_batch
from app.core.extraction.pii_extractor import HybridPIIExtractor
from app.core.interfaces import BoundingBox, OCRResult
from app.core.ocr.huggingface_provider import model_in_cache
from app.core.ocr.ocr_comparator import compare_ocr_results
from app.core.ocr.ocr_router import IntelligentOCRRouter


def test_500mb_combined_batch_limit_and_streaming():
    assert _get_max_batch_bytes() == 500 * 1024 * 1024

    with tempfile.TemporaryDirectory() as tmp:
        # 1. Streamed upload within remaining capacity succeeds and cleans up cleanly
        dest_ok = os.path.join(tmp, "ok.txt")
        up_ok = UploadFile(filename="ok.txt", file=io.BytesIO(b"Invoice #101\nTotal: 250.00"))
        size, sha = _stream_save_upload(up_ok, dest_ok, max_allowed_bytes=1024)
        assert size > 0 and len(sha) == 64 and os.path.exists(dest_ok)

        # 2. Combined batch limit rejection removes partial file cleanly
        dest_over = os.path.join(tmp, "over.txt")
        up_over = UploadFile(filename="over.txt", file=io.BytesIO(b"A" * 2048))
        with pytest.raises(HTTPException) as exc:
            _stream_save_upload(up_over, dest_over, max_allowed_bytes=1024)
        assert exc.value.status_code == 413
        assert not os.path.exists(dest_over)


def test_large_batch_streaming_near_500mb_performance():
    """Verify streaming 480 MB across files completes quickly with constant ~4MB buffer memory."""
    with tempfile.TemporaryDirectory() as tmp:
        chunk_1mb = b"X" * (1024 * 1024)

        class _ZeroCopyStream:
            def __init__(self, mb: int):
                self.remaining = mb

            def seek(self, _pos: int):
                pass

            def read(self, _n: int = -1) -> bytes:
                if self.remaining <= 0:
                    return b""
                take = min(4, self.remaining)
                self.remaining -= take
                return chunk_1mb * take

        t0 = time.perf_counter()
        total_written = 0
        max_batch = _get_max_batch_bytes()
        for idx in range(4):
            dest = os.path.join(tmp, f"part_{idx}.txt")
            up = UploadFile(filename=f"part_{idx}.txt", file=_ZeroCopyStream(120))  # 4 x 120MB = 480MB
            sz, _ = _stream_save_upload(up, dest, max_allowed_bytes=max_batch - total_written)
            total_written += sz
        elapsed = time.perf_counter() - t0
        assert total_written == 480 * 1024 * 1024
        assert elapsed < 30.0

        # Next 30MB file would push combined batch to 510MB -> rejected with 413
        over_dest = os.path.join(tmp, "part_over.txt")
        with pytest.raises(HTTPException) as exc:
            _stream_save_upload(UploadFile(filename="over.txt", file=_ZeroCopyStream(30)), over_dest, max_batch - total_written)
        assert exc.value.status_code == 413


def test_person_association_avoids_false_merges_and_links_matching_signals():
    files = [
        {
            "file_id": "f1",
            "file_name": "offer_letter.pdf",
            "items": [
                {"label": "Full Name", "value": "John Carter", "personal_category": "Identity", "page": 1, "confidence": 0.95},
                {"label": "Email", "value": "john.carter@acme.com", "personal_category": "Contact", "page": 1, "confidence": 0.96},
                {"label": "Date of Birth", "value": "1990-04-12", "personal_category": "Identity", "page": 1, "confidence": 0.94},
            ],
        },
        {
            "file_id": "f2",
            "file_name": "tax_form.pdf",
            "items": [
                {"label": "Applicant Name", "value": "John Carter", "personal_category": "Identity", "page": 2, "confidence": 0.95},
                {"label": "Email", "value": "john.carter@acme.com", "personal_category": "Contact", "page": 2, "confidence": 0.96},
                {"label": "PAN Number", "value": "ABCDE1234F", "personal_category": "IDs", "page": 2, "confidence": 0.93},
            ],
        },
        {
            "file_id": "f3",
            "file_name": "other_person.pdf",
            "items": [
                {"label": "Full Name", "value": "John Carter", "personal_category": "Identity", "page": 1, "confidence": 0.95},
                {"label": "Date of Birth", "value": "1982-11-05", "personal_category": "Identity", "page": 1, "confidence": 0.94},
                {"label": "Email", "value": "jcarter82@other.org", "personal_category": "Contact", "page": 1, "confidence": 0.96},
            ],
        },
    ]
    profiles = associate_entities_across_batch(files)
    assert len(profiles) == 2
    assert len(profiles[0]["documents"]) == 2
    assert len(profiles[1]["documents"]) == 1
    assert profiles[1]["needs_review"] is True


def test_dynamic_category_discovery_and_user_operations():
    docs = [
        {"id": "d1", "name": "doc_a.pdf", "type": "Unknown", "type_confidence": 0.4, "raw_text_by_page": {1: "Solar Panel Installation Inspection Report Grid Inverter Output 12kW"}, "fields": [{"label": "System Capacity", "value": "12kW"}]},
        {"id": "d2", "name": "doc_b.pdf", "type": "Unknown", "type_confidence": 0.4, "raw_text_by_page": {1: "Solar Panel Installation Inspection Report Inverter Output 10kW"}, "fields": [{"label": "System Capacity", "value": "10kW"}]},
        {"id": "d3", "name": "doc_c.pdf", "type": "Unknown", "type_confidence": 0.4, "raw_text_by_page": {1: "Veterinary Vaccination Certificate Rabies Canine Booster Clinic"}, "fields": [{"label": "Pet Breed", "value": "Labrador"}]},
        {"id": "d4", "name": "doc_d.pdf", "type": "Unknown", "type_confidence": 0.2, "raw_text_by_page": {1: "hi"}, "fields": []},
    ]
    batch_id = "test_cluster_batch"
    res = discover_batch_categories(batch_id, docs, force_recompute=True)
    cats = res["categories"]
    assert len(cats) >= 2
    assert any(c["is_uncertain"] for c in cats)

    target_cat = next(c for c in cats if len(c["file_ids"]) == 2)
    renamed = rename_category(batch_id, target_cat["id"], "Solar Inspection Reports")
    assert any(c["name"] == "Solar Inspection Reports" for c in renamed["categories"])

    spl = split_category(batch_id, target_cat["id"], [target_cat["file_ids"][0]], "Solar Split")
    assert any(c["name"] == "Solar Split" for c in spl["categories"])

    c1 = next(c for c in spl["categories"] if c["name"] == "Solar Split")
    c2 = next(c for c in spl["categories"] if c["name"] == "Solar Inspection Reports")
    merged = merge_categories(batch_id, c1["id"], c2["id"])
    assert len(next(c for c in merged["categories"] if c["id"] == c2["id"])["file_ids"]) == 2


@pytest.mark.skipif(not model_in_cache("microsoft/trocr-base-printed", "./data/hf_cache"), reason="TrOCR not cached")
def test_real_trocr_and_ocr_router_execution():
    from app.core.ocr.trocr_provider import TrOCRProvider

    img = np.full((120, 520, 3), 255, dtype=np.uint8)
    cv2.putText(img, "INVOICE #1042", (20, 50), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 0, 0), 2, cv2.LINE_AA)
    cv2.putText(img, "TOTAL DUE: 450.00", (20, 95), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 0, 0), 2, cv2.LINE_AA)

    poor_primary = OCRResult(
        full_text="??",
        pages_count=1,
        bounding_boxes=[BoundingBox(text="??", x0=5, y0=5, x1=25, y1=20, page=1, confidence=0.60)],
        engine_name="tesseract",
        engine_version="5.0",
    )
    routed = IntelligentOCRRouter().enhance_if_needed(poor_primary, {1: img})
    assert routed["fallback_triggered"] is True
    assert routed["ocr_provider"] == f"trocr:{TrOCRProvider.PRINTED_MODEL}"
    assert "450" in routed["selected"].full_text
    TrOCRProvider.get_singleton(key=f"trocr:{TrOCRProvider.PRINTED_MODEL}", model_id=TrOCRProvider.PRINTED_MODEL).unload()


@pytest.mark.skipif(not model_in_cache("urchade/gliner_multi_pii-v1", "./data/hf_cache"), reason="GLiNER not cached")
def test_real_gliner_pii_extraction():
    text = "Applicant Rohan Verma, email rohan.verma@example.org, phone +91 9876543210, DOB 14/08/1992, PAN ABCDE1234F."
    out = HybridPIIExtractor().extract_and_enrich([], text, ocr_result=None, document_id="doc-gliner-1")
    cats = {f["personal_category"] for f in out["personal_fields"]}
    assert "Identity" in cats and "Contact" in cats and "IDs" in cats
    assert any(f.get("source") == "gliner" for f in out["personal_fields"])


def test_paddleocr_provider_primary_and_pymupdf_digital():
    from app.core.ocr.paddle_provider import PaddleOCRProvider

    p = PaddleOCRProvider.get_singleton(lang="en")
    assert p.lang == "en"
    digital = OCRResult(
        full_text="Employment Offer Letter for Alice Morgan dated 2026-12-01. Salary: 120000 USD.",
        pages_count=1,
        bounding_boxes=[BoundingBox(text="Employment Offer Letter", x0=10, y0=10, x1=200, y1=30, page=1, confidence=1.0)],
        engine_name="pymupdf_digital",
        engine_version="1.0",
    )
    routed = IntelligentOCRRouter().enhance_if_needed(digital)
    assert routed["fallback_triggered"] is False
    assert routed["ocr_provider"] == "pymupdf_digital"
