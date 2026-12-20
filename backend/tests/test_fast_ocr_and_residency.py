"""Unit and Integration Tests for High-Performance OCR Stage.

Tests:
1. TrOCR singleton initialization and device allocation
2. Direct text-layer bypass for PDFs (recording "text_layer")
3. Scanned page OCR execution (recording "ocr")
4. Content-hash based OCR result caching
5. Configuration fallback switch (OCR_ENGINE=tesseract vs trocr)
6. Preserved audit record and bounding box structures
"""

import os
import pytest
import cv2
import numpy as np
import fitz
from app.core.config import get_app_settings
from app.adapters.ocr import get_ocr_engine, TrOCREngine, HybridOCREngine
from app.core.interfaces import OCRResult, BoundingBox


@pytest.fixture
def sample_pdf_with_text() -> bytes:
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text(fitz.Point(50, 72), "INVOICE NUMBER: INV-2026-9999\nTOTAL AMOUNT: $500.00", fontsize=12)
    pdf_bytes = doc.tobytes()
    doc.close()
    return pdf_bytes


@pytest.fixture
def sample_scanned_image() -> bytes:
    # 200x50 white image with black text simulated
    img = np.full((100, 300, 3), 255, dtype=np.uint8)
    cv2.putText(img, "TEST OCR LINE", (10, 50), cv2.FONT_HERSHEY_SIMPLEX, 1, (0, 0, 0), 2)
    _, encoded = cv2.imencode(".png", img)
    return encoded.tobytes()


def test_text_layer_bypass_records_method(sample_pdf_with_text):
    """PDFs with existing text layer must extract text directly and record 'text_layer'."""
    engine = TrOCREngine()
    res = engine.extract_text(sample_pdf_with_text, "pdf")

    assert res.pages_count == 1
    assert "INV-2026-9999" in res.full_text
    assert res.page_methods == ["text_layer"]
    assert len(res.bounding_boxes) > 0


def test_content_hash_caching(sample_pdf_with_text):
    """Second extraction of identical content hash returns from cache."""
    engine = TrOCREngine()
    res1 = engine.extract_text(sample_pdf_with_text, "pdf")
    res2 = engine.extract_text(sample_pdf_with_text, "pdf")

    assert res1.full_text == res2.full_text
    assert res1.page_methods == res2.page_methods


def test_scanned_image_records_ocr_method(sample_scanned_image):
    """Image files must be recognized via OCR and record 'ocr'."""
    engine = TrOCREngine()
    res = engine.extract_text(sample_scanned_image, "png")

    assert res.pages_count == 1
    assert res.page_methods == ["ocr"]


def test_engine_factory_config_switch(monkeypatch):
    """Changing OCR_ENGINE config switch allows switching back to legacy Hybrid engine."""
    import app.adapters.ocr as ocr_mod
    monkeypatch.setattr(ocr_mod, "_ocr_engine_singleton", None)

    # Force legacy engine via environment variable
    monkeypatch.setenv("OCR_ENGINE", "tesseract")
    legacy_engine = ocr_mod.get_ocr_engine()
    assert isinstance(legacy_engine, HybridOCREngine)

    # Force TrOCR engine
    monkeypatch.setattr(ocr_mod, "_ocr_engine_singleton", None)
    monkeypatch.setenv("OCR_ENGINE", "trocr")
    trocr_engine = ocr_mod.get_ocr_engine()
    assert isinstance(trocr_engine, TrOCREngine)


def test_noisy_gibberish_escalates_to_rapidocr_by_quality(monkeypatch):
    """Long Tesseract grain-noise gibberish must escalate to shorter, cleaner RapidOCR output."""
    import numpy as np
    from app.core import layout_extractor as le
    from app.core.interfaces import BoundingBox, OCRResult
    from app.core.ocr.paddle_provider import PaddleOCRProvider

    gibberish_words = ["ee", "aa", "eS", "ae", "ou", "a", "x", "p", "q", "z"] * 30
    gibberish_res = OCRResult(
        full_text=" ".join(gibberish_words),
        pages_count=1,
        bounding_boxes=[
            BoundingBox(text=w, x0=0, y0=0, x1=10, y1=10, page=1, confidence=0.25)
            for w in gibberish_words
        ],
        engine_name="tesseract",
        engine_version="pytesseract",
        page_methods=["page_1:tesseract"],
    )
    clean_words = ["PURCHASE", "ORDER", "PO-89628", "Vendor:", "Summit", "Peak"]
    clean_res = OCRResult(
        full_text="PURCHASE ORDER\nPO-89628\nVendor: Summit Peak",
        pages_count=1,
        bounding_boxes=[
            BoundingBox(text=w, x0=0, y0=0, x1=50, y1=15, page=1, confidence=0.96)
            for w in clean_words
        ],
        engine_name="paddleocr:en",
        engine_version="rapidocr",
        page_methods=["page_1:rapidocr"],
    )

    class _FakePaddle:
        def recognize_page_images(self, pages):
            return clean_res

    monkeypatch.setattr(le, "_tesseract_ocr_page", lambda page_num, img: gibberish_res)
    monkeypatch.setattr(PaddleOCRProvider, "get_singleton", classmethod(lambda cls, lang="en": _FakePaddle()))

    img = np.full((200, 300, 3), 200, dtype=np.uint8)
    img[20:40, 20:100] = 0
    selected, provider, escalated, _ = le._run_page_ocr_with_fallback(
        1, img, quality={"noise_level": 21889}
    )
    assert escalated is True
    assert provider == "paddleocr:en"
    assert "PURCHASE ORDER" in selected.full_text


def test_preprocess_inverts_dark_mode_and_sharpens_blur():
    """Dark-mode screenshots should invert to dark-on-light and blurred pages should sharpen."""
    import cv2
    import numpy as np
    from app.core.preprocessing import preprocess_image

    # 1. Dark background with white text
    dark = np.full((240, 480, 3), 20, dtype=np.uint8)
    cv2.putText(dark, "INV-1001", (40, 120), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (240, 240, 240), 3)
    prep_dark, meta_dark = preprocess_image(dark)
    assert meta_dark["inverted_dark_bg"] is True
    assert float(np.mean(prep_dark)) > 150.0

    # 2. Blurred white-background image
    light = np.full((240, 480, 3), 245, dtype=np.uint8)
    cv2.putText(light, "TOTAL 450", (40, 120), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (15, 15, 15), 3)
    blurred = cv2.GaussianBlur(light, (9, 9), 3.0)
    _, meta_blur = preprocess_image(blurred)
    assert meta_blur["is_blurred"] is True if "is_blurred" in meta_blur else meta_blur["sharpened"] is True


def test_table_rows_emit_fields_when_no_colon_labels(tmp_path):
    """Tables without Label: Value colons should still populate fields from Header + Cell."""
    import fitz
    from app.core.layout_extractor import LayoutAwareExtractor

    pdf_path = tmp_path / "visitor_table.pdf"
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((60, 140), "SITE VISITOR REGISTER", fontsize=14)
    rows = [
        ("Name", "Mobile", "Purpose"),
        ("Arjun Mehta", "9876500123", "Delivery"),
        ("Priya Nair", "9123456789", "Interview"),
    ]
    for r_i, (c1, c2, c3) in enumerate(rows):
        y = 200 + r_i * 28
        page.insert_text((60, y), c1, fontsize=11)
        page.insert_text((240, y), c2, fontsize=11)
        page.insert_text((420, y), c3, fontsize=11)
    doc.save(str(pdf_path))
    doc.close()

    extractor = LayoutAwareExtractor()
    out = extractor.extract_from_file(str(pdf_path))
    assert out.tables, "Expected table detector to find the 3-column table"
    assert out.fields, "Expected table-to-field fallback to populate fields"
    values = [f["value"] for f in out.fields]
    assert "Arjun Mehta" in values
    assert "9876500123" in values


def test_external_ai_masks_pii_before_sending_and_unmasks_locally(monkeypatch):
    """Groq/Gemini calls must mask structured PII before HTTP POST and restore values locally."""
    import json
    from app.core import personal_details as pd

    monkeypatch.setenv("ENABLE_EXTERNAL_AI", "true")
    monkeypatch.setenv("GROQ_API_KEY", "dummy-test-key")
    monkeypatch.setenv("MASK_PII_BEFORE_EXTERNAL_AI", "true")

    sent_payloads = []

    class _FakeResp:
        status_code = 200

        def json(self):
            return {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "document_type": "Bank Letter",
                                    "fields": [
                                        {"label": "Name", "value": "[NAME_1]", "is_personal": True},
                                        {"label": "Phone", "value": "[PHONE_1]", "is_personal": True},
                                        {"label": "Email", "value": "[EMAIL_1]", "is_personal": True},
                                        {"label": "PAN", "value": "[PAN_1]", "is_personal": True},
                                    ],
                                    "tables": [],
                                }
                            )
                        }
                    }
                ]
            }

    def _fake_post(url, headers=None, json=None, timeout=25):
        sent_payloads.append(json)
        return _FakeResp()

    monkeypatch.setattr(pd.requests, "post", _fake_post)

    raw_doc = (
        "Name: Arjun Mehta\n"
        "Mobile: 9876500123\n"
        "Email: arjun.mehta@example.test\n"
        "PAN: AKXPM5521D\n"
        "Aadhaar: 5521 8830 9147\n"
    )
    out = pd._call_groq_json(raw_doc)
    assert out is not None
    assert len(sent_payloads) == 1
    sent_text = sent_payloads[0]["messages"][1]["content"]
    for secret in ("Arjun Mehta", "9876500123", "arjun.mehta@example.test", "AKXPM5521D", "5521 8830 9147"):
        assert secret not in sent_text, f"PII leaked to external AI: {secret}"
    for token in ("[NAME_1]", "[PHONE_1]", "[EMAIL_1]", "[PAN_1]", "[AADHAAR_1]"):
        assert token in sent_text

    restored = {f["label"]: f["value"] for f in out["fields"]}
    assert restored["Name"] == "Arjun Mehta"
    assert restored["Phone"] == "9876500123"
    assert restored["Email"] == "arjun.mehta@example.test"
    assert restored["PAN"] == "AKXPM5521D"

    # Unlabeled sentence name, date, Voter ID, and blocking raw images for Gemini
    sentence_masked, tok_map = pd.mask_pii_for_external_ai(
        "I, Priya Nair, born 03/11/1977, Voter ID TLM7712093."
    )
    assert "Priya Nair" not in sentence_masked
    assert "03/11/1977" not in sentence_masked
    assert "TLM7712093" not in sentence_masked
    assert "[DATE_1]" in sentence_masked
    assert "[VOTER_1]" in sentence_masked

    monkeypatch.setenv("GEMINI_API_KEY", "dummy-gemini-key")
    gemini_payloads = []

    class _FakeGemResp:
        status_code = 200

        def json(self):
            return {"candidates": [{"content": {"parts": [{"text": '{"document_type":"Note","fields":[],"tables":[]}'}]}}]}

    def _fake_gem_post(url, json=None, timeout=18):
        gemini_payloads.append(json)
        return _FakeGemResp()

    monkeypatch.setattr(pd.requests, "post", _fake_gem_post)
    pd._call_gemini_json("No PII tokens here", [(1, "image/png", "RAW_IMAGE_B64")])
    assert len(gemini_payloads) == 1
    parts = gemini_payloads[0]["contents"][0]["parts"]
    assert all("inline_data" not in p for p in parts), "Raw image must NOT be sent when masking is enabled"


def test_file_model_encrypts_raw_text_and_clamav_fails_closed():
    """FileModel.raw_text_by_page & stage_timings must use EncryptedText, and ClamAVScanner must fail closed."""
    from app.models.db import EncryptedText, FileModel
    from app.adapters.virus import ClamAVScanner

    assert isinstance(FileModel.__table__.c.raw_text_by_page.type, EncryptedText)
    assert isinstance(FileModel.__table__.c.stage_timings.type, EncryptedText)

    scanner = ClamAVScanner()
    scanner.host = "127.0.0.1"
    scanner.port = 19999  # closed port
    ok, reason = scanner.scan(b"hello")
    assert ok is False
    assert reason and "unreachable" in reason.lower()


def test_direct_rapidocr_on_blurred_and_stacked_form_pairing(monkeypatch, tmp_path):
    """Blurred/dark pages skip Tesseract for RapidOCR directly, and stacked labels pair with values below."""
    import fitz
    import numpy as np
    from app.core import layout_extractor as le
    from app.core.interfaces import BoundingBox, OCRResult
    from app.core.ocr.paddle_provider import PaddleOCRProvider

    tess_called = {"count": 0}

    def _fail_if_tess(*args, **kwargs):
        tess_called["count"] += 1
        return None

    rapid_words = ["INVOICE", "#42", "Vendor:", "Horizon", "Cloud", "Labs", "Total:", "1240.00", "Date:", "2026-12-19"]
    rapid_res = OCRResult(
        full_text="INVOICE #42\nVendor: Horizon Cloud Labs\nTotal: 1240.00\nDate: 2026-12-19",
        pages_count=1,
        bounding_boxes=[BoundingBox(text=w, x0=0, y0=0, x1=50, y1=15, page=1, confidence=0.95) for w in rapid_words],
        engine_name="paddleocr:en",
        engine_version="rapidocr",
        page_methods=["page_1:rapidocr"],
    )

    class _FakePaddle:
        def recognize_page_images(self, pages):
            return rapid_res

    monkeypatch.setattr(le, "_tesseract_ocr_page", _fail_if_tess)
    monkeypatch.setattr(PaddleOCRProvider, "get_singleton", classmethod(lambda cls, lang="en": _FakePaddle()))

    img = np.full((120, 240, 3), 240, dtype=np.uint8)
    img[20:50, 20:100] = 0
    selected, provider, _, _ = le._run_page_ocr_with_fallback(1, img, quality={"is_blurred": True})
    assert tess_called["count"] == 0
    assert provider == "paddleocr:en"

    # Stacked above-below form PDF (no colons)
    pdf_path = tmp_path / "stacked_form.pdf"
    doc = fitz.open()
    p = doc.new_page(width=595, height=842)
    p.insert_text((72, 100), "APPLICATION FORM - PERSONAL DETAILS", fontsize=14)
    p.insert_text((72, 160), "Applicant Name", fontsize=11)
    p.insert_text((72, 178), "Arjun Mehta", fontsize=12)
    p.insert_text((72, 240), "Account Number", fontsize=11)
    p.insert_text((72, 258), "004599120371", fontsize=12)
    doc.save(str(pdf_path))
    doc.close()

    out = le.LayoutAwareExtractor().extract_from_file(str(pdf_path))
    pairs = {f["label"]: f["value"] for f in out.fields}
    assert pairs.get("Applicant Name") == "Arjun Mehta"
    assert pairs.get("Account Number") == "004599120371"
