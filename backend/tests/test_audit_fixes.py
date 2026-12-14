"""Regression tests for security, format parity, deduplication, DB models, and email safeguards."""

import io
import os
import time
import zipfile
from datetime import datetime, timedelta, timezone

import docx
import fitz
import pytest
from fastapi.testclient import TestClient

from app.api.app import create_app
from app.core.auth import require_role
from app.core.extraction.pii_extractor import HybridPIIExtractor
from app.core.personal_pdf import build_encrypted_personal_pdf, validate_send_inputs
from app.models.db import DownloadModel, MultipartUploadModel, NotificationModel


def test_require_role_enforces_403_for_wrong_role():
    class DummyUser:
        role = "uploader"

    checker = require_role("admin")
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as exc:
        checker(user=DummyUser())
    assert exc.value.status_code == 403


def test_download_and_notification_models_have_expected_columns():
    dl_cols = {c.name for c in DownloadModel.__table__.columns}
    nt_cols = {c.name for c in NotificationModel.__table__.columns}
    mp_cols = {c.name for c in MultipartUploadModel.__table__.columns}
    assert {"id", "user_id", "batch_id", "file_path", "format", "status", "expires_at", "created_at"} <= dl_cols
    assert {"id", "user_id", "batch_id", "notification_type", "channel", "recipient", "status", "created_at"} <= nt_cols
    assert {"id", "user_id", "batch_id", "filename", "upload_id", "status"} <= mp_cols


def test_pii_extractor_does_not_duplicate_email_field():
    ext = HybridPIIExtractor()
    existing = [{"label": "Contact Email", "value": "alice.test@example.com", "confidence": 0.95, "page": 1}]
    res = ext.extract_and_enrich(
        existing_fields=existing,
        full_text="Contact Email: alice.test@example.com\nTotal: $100.00",
        ocr_result=None,
        document_id="doc-1",
    )
    emails = [f for f in res["fields"] if "alice.test@example.com" in str(f.get("value", "")).lower()]
    assert len(emails) == 1
    assert emails[0].get("is_personal") is True


def test_query_token_rejected_and_csv_formula_neutralized(tmp_path):
    from app.models.db import init_db
    init_db()
    app = create_app()
    client = TestClient(app)

    client.post("/api/register", json={"name": "SecUser", "email": "sec@example.test", "password": "Password123!"})
    tok = client.post("/api/login", json={"email": "sec@example.test", "password": "Password123!"}).json()["token"]
    hdr = {"Authorization": f"Bearer {tok}"}

    # Query param token must NOT authenticate (use fresh TestClient with no login cookie)
    fresh_client = TestClient(app)
    r_q = fresh_client.get(f"/api/batches?token={tok}")
    assert r_q.status_code == 401

    # CSV formula injection check
    bid = client.post("/api/batches", json={"name": "CSV Sec"}, headers=hdr).json()["id"]
    txt = "INVOICE\nInvoice Number: INV-77\nBill To: =CMD('calc')\nNote: +1+1\nTotal Amount: $50.00\n"
    client.post("/api/batches", json={"name": "unused"}, headers=hdr)
    client.post(f"/api/batches/{bid}/files", files=[("files", ("inv.txt", txt.encode(), "text/plain"))], headers=hdr)
    client.post(f"/api/batches/{bid}/start", headers=hdr)
    for _ in range(30):
        bd = client.get(f"/api/batches/{bid}", headers=hdr).json()
        if all(f["stage"] in ("Done", "Failed") for f in bd["files"]):
            break
        time.sleep(0.2)

    dl = client.get(f"/api/batches/{bid}/download", headers=hdr)
    assert dl.status_code == 200
    with zipfile.ZipFile(io.BytesIO(dl.content)) as zf:
        scsv = zf.read("structured_details.csv").decode("utf-8-sig")
        assert "'=CMD" in scsv
        assert "'+1+1" in scsv


def test_word_text_csv_classified_and_extract_invoice_details():
    from app.models.db import init_db
    init_db()
    app = create_app()
    client = TestClient(app)

    client.post("/api/register", json={"name": "ParityUser", "email": "parity@example.test", "password": "Password123!"})
    tok = client.post("/api/login", json={"email": "parity@example.test", "password": "Password123!"}).json()["token"]
    hdr = {"Authorization": f"Bearer {tok}"}

    bid = client.post("/api/batches", json={"name": "Parity"}, headers=hdr).json()["id"]
    inv_txt = (
        "INVOICE\nInvoice Number: INV-9001\nInvoice Date: 03/04/2026\n"
        "Bill To: Priya Nair\nEmail: priya.nair@example.test\nTotal Amount: 1,25,000.00\n"
    )
    doc_buf = io.BytesIO()
    d = docx.Document()
    for ln in inv_txt.splitlines():
        d.add_paragraph(ln)
    d.save(doc_buf)
    csv_bytes = b"Field,Value\nInvoice Number,INV-9001\nInvoice Date,03/04/2026\nTotal Amount,125000.00\nEmail,priya.nair@example.test\n"

    client.post(
        f"/api/batches/{bid}/files",
        files=[
            ("files", ("inv.docx", doc_buf.getvalue(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")),
            ("files", ("inv.txt", inv_txt.encode(), "text/plain")),
            ("files", ("inv.csv", csv_bytes, "text/csv")),
        ],
        headers=hdr,
    )
    client.post(f"/api/batches/{bid}/start", headers=hdr)
    for _ in range(30):
        bd = client.get(f"/api/batches/{bid}", headers=hdr).json()
        if all(f["stage"] in ("Done", "Failed") for f in bd["files"]):
            break
        time.sleep(0.2)

    by_name = {f["name"]: f for f in bd["files"]}
    for fn in ("inv.docx", "inv.txt", "inv.csv"):
        assert by_name[fn]["type"] == "Invoice"
        assert len(by_name[fn]["fields"]) >= 3
        emails = [x for x in by_name[fn]["fields"] if "priya.nair@example.test" in str(x.get("value", "")).lower()]
        assert len(emails) == 1


def test_encrypted_pdf_requires_password_and_send_validation():
    _, err_em = validate_send_inputs("bad-email", "ValidPass1!")
    assert err_em is not None
    _, err_pw = validate_send_inputs("user@example.test", "1234567")
    assert err_pw is not None

    pdf_bytes, cnt = build_encrypted_personal_pdf(
        batch_name="Test Batch",
        created_at_str="2026-12-14",
        total_files=1,
        personal_files=[{
            "file_name": "id.txt",
            "doc_type": "ID Document",
            "items": [{"label": "PAN", "value": "ABCDE1234F", "personal_category": "IDs", "person_group": "Test Person"}],
        }],
        password="MySecret@99",
    )
    assert cnt == 1
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    assert doc.needs_pass
    assert not doc.authenticate("wrongpass")
    assert doc.authenticate("MySecret@99")
    doc.close()
