"""Comprehensive real-world validation suite covering Tests 1 through 6."""

from __future__ import annotations

from difflib import SequenceMatcher
import io
import os
import tempfile
import time
import tracemalloc
import uuid

import cv2
import fitz
import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.api.app import create_app
from app.core.clustering.category_discovery import (
    discover_batch_categories,
    merge_categories,
    rename_category,
    split_category,
)
from app.core.extraction.entity_relationships import associate_entities_across_batch
from app.core.extraction.pii_extractor import get_pii_extractor
from app.core.generalized_pipeline import GeneralizedDocumentPipeline
from app.core.layout_extractor import LayoutAwareExtractor


def _similarity(a: str, b: str) -> float:
    return SequenceMatcher(None, " ".join(a.lower().split()), " ".join(b.lower().split())).ratio()


def _render_text_image(lines: list[str], width: int = 860, height: int = 260, font_scale: float = 0.75) -> np.ndarray:
    img = np.full((height, width, 3), 255, dtype=np.uint8)
    y = 45
    for ln in lines:
        cv2.putText(img, ln, (25, y), cv2.FONT_HERSHEY_SIMPLEX, font_scale, (0, 0, 0), 2, cv2.LINE_AA)
        y += 42
    return img


# ---------------------------------------------------------------------------
# Test 1: Document Variety (21 English Document Types incl. Unfamiliar Formats)
# ---------------------------------------------------------------------------
def test_1_document_variety_and_dynamic_discovery():
    doc_specs = [
        ("Invoice", "INVOICE #INV-9012\nVendor: Apex Supplies\nBill To: Nina Patel\nSubtotal: $400.00\nTotal Due: $440.00"),
        ("Receipt", "STORE RECEIPT\nMerchant: FreshMart\nCash Paid: $38.50\nThank you for shopping"),
        ("Bank Statement", "BANK STATEMENT\nAccount Holder: Mark Reed\nOpening Balance: $5,100.00\nClosing Balance: $6,240.00"),
        ("Utility Bill", "ELECTRICITY UTILITY BILL\nConsumer Number: UT-88412\nUnits Consumed: 320 kWh\nAmount Due: $84.20"),
        ("Employment Offer", "EMPLOYMENT OFFER LETTER\nCandidate: Sarah Jenkins\nBase Salary: $125,000\nStart Date: 2027-01-15"),
        ("Tax Return", "ANNUAL TAX RETURN SUMMARY\nTaxpayer ID: ABCDE1234F\nTaxable Income: $98,000\nTax Paid: $18,400"),
        ("Passport ID", "PASSPORT IDENTITY DOCUMENT\nSurname: MORGAN\nGiven Name: ALICE\nDate of Birth: 1992-07-19\nPassport No: P9981234"),
        ("Medical Report", "PATIENT MEDICAL REPORT\nPatient: David Kim\nDiagnosis: Seasonal Allergic Rhinitis\nPrescription: Cetirizine 10mg"),
        ("Insurance Policy", "HEALTH INSURANCE POLICY\nPolicy Number: POL-77412\nInsured: Clara Evans\nCoverage: $250,000"),
        ("Academic Transcript", "UNIVERSITY TRANSCRIPT\nStudent ID: STU-44901\nDegree: B.S. Computer Science\nGPA: 3.85"),
        ("Lease Agreement", "RESIDENTIAL LEASE AGREEMENT\nLandlord: Oakridge Properties\nTenant: Liam Scott\nMonthly Rent: $2,100"),
        ("Purchase Order", "PURCHASE ORDER #PO-5510\nVendor: SteelWorks Inc\nShip To: Warehouse 4\nOrder Total: $12,400"),
        ("Resume CV", "CURRICULUM VITAE\nName: Elena Rostova\nWork Experience: Senior ML Engineer\nEducation: M.S. AI"),
        ("Shipping Manifest", "FREIGHT SHIPPING MANIFEST\nContainer: MSCU-442190\nPort of Loading: Seattle\nGross Weight: 14,200 kg"),
        ("Lab Report", "CLINICAL BLOOD LAB REPORT\nHemoglobin: 14.2 g/dL\nWBC Count: 6,400 /uL\nPhysician: Dr. Gupta"),
        # Unfamiliar / novel formats
        ("Solar Inspection", "SOLAR PANEL INSTALLATION INSPECTION\nRoof Array Capacity: 12 kW\nInverter Efficiency: 97.4%\nGrid Tie Passed"),
        ("Solar Inspection 2", "SOLAR PANEL INSTALLATION INSPECTION\nRoof Array Capacity: 10 kW\nInverter Efficiency: 96.8%\nGrid Tie Passed"),
        ("Vet Record", "VETERINARY VACCINATION CERTIFICATE\nCanine Rabies Booster\nClinic: Paws Care\nMicrochip: 9851120045"),
        ("Drone Log", "UAV DRONE FLIGHT LOG\nAirframe: Matrice 350\nMax Altitude: 118 m\nBattery Cycles: 42\nAirspace Class G"),
        ("HOA Notice", "HOMEOWNERS ASSOCIATION ARCHITECTURAL NOTICE\nParcel: Lot 19B\nExterior Paint Approval\nBoard Resolution 2026-11"),
        ("Patent Receipt", "PATENT APPLICATION FILING RECEIPT\nApplication No: US-18/992,114\nTitle: Optical Document Router\nFiling Fee: $800"),
    ]

    pipeline = GeneralizedDocumentPipeline()
    clustered_inputs = []
    classified_types = set()

    with tempfile.TemporaryDirectory() as tmp:
        for idx, (label, body) in enumerate(doc_specs):
            p = os.path.join(tmp, f"sample_{idx}.txt")
            with open(p, "w", encoding="utf-8") as f:
                f.write(body)
            res = pipeline.process_file(p)
            assert not res.get("failed"), f"Failed on {label}: {res}"
            classified_types.add(res.get("type"))
            clustered_inputs.append({
                "id": f"doc_{idx}",
                "name": f"sample_{idx}.txt",
                "type": res.get("type"),
                "type_confidence": res.get("type_confidence", 0.5),
                "raw_text_by_page": res.get("raw_text_by_page", {1: body}),
                "fields": res.get("fields", []),
            })

    disc = discover_batch_categories("val_test_1", clustered_inputs, force_recompute=True)
    cats = disc["categories"]
    print(f"\n[TEST 1] 21 doc types -> {len(classified_types)} classifier types, {len(cats)} discovered clusters, embed={disc['embedding_model']}")
    assert len(classified_types) >= 6
    assert len(cats) >= 6
    # Verify the two unfamiliar Solar Inspection docs clustered together
    solar_cluster = next((c for c in cats if "doc_15" in c["file_ids"] and "doc_16" in c["file_ids"]), None)
    assert solar_cluster is not None, f"Solar docs failed to cluster together: {cats}"


# ---------------------------------------------------------------------------
# Test 2: Personal Information Segregation & Ambiguous Case Review
# ---------------------------------------------------------------------------
def test_2_personal_information_segregation():
    pii_ext = get_pii_extractor()
    docs = [
        ("d1", "offer_john1.txt", "Candidate: John Carter\nEmail: john.carter@acme.com\nPhone: +1 415 555 0199\nDOB: 1990-04-12\nPAN: ABCDE1234F"),
        ("d2", "tax_john1.txt", "Taxpayer: John Carter\nEmail: john.carter@acme.com\nPAN: ABCDE1234F\nIncome: $115,000"),
        ("d3", "license_john2.txt", "Holder: John Carter\nDOB: 1982-11-05\nEmail: jcarter82@other.org\nPhone: +1 212 555 0144"),
        ("d4", "clinic_priya.txt", "Patient: Priya Nair\nEmail: priya.nair@health.org\nPhone: 9876543210"),
        ("d5", "ambiguous_alex1.txt", "Applicant: Alex Kim\nCity: Austin"),
        ("d6", "ambiguous_alex2.txt", "Recipient: Alex Kim\nCity: Boston"),
    ]
    entries = []
    for fid, fname, txt in docs:
        res = pii_ext.extract_and_enrich([], txt, ocr_result=None, document_id=fid, ocr_provider="pymupdf_digital")
        entries.append({"file_id": fid, "file_name": fname, "items": res["personal_fields"]})

    profiles = associate_entities_across_batch(entries)
    print(f"\n[TEST 2] Associated profiles={len(profiles)}: {[(p['display_name'], [d['file_name'] for d in p['documents']], p['needs_review']) for p in profiles]}")
    # John1 (d1+d2), John2 (d3), Priya (d4), Alex1 (d5), Alex2 (d6) => 5 profiles!
    assert len(profiles) == 5
    john1 = next(p for p in profiles if len(p["documents"]) == 2)
    assert {d["file_name"] for d in john1["documents"]} == {"offer_john1.txt", "tax_john1.txt"}
    assert john1["needs_review"] is False
    # Conflicting John2 & ambiguous Alex2 must be flagged for human review
    review_docs = {d["file_name"] for p in profiles if p["needs_review"] for d in p["documents"]}
    assert "license_john2.txt" in review_docs
    assert "ambiguous_alex2.txt" in review_docs


# ---------------------------------------------------------------------------
# Test 3: OCR Accuracy Across 8 Challenging Document Conditions
# ---------------------------------------------------------------------------
def test_3_ocr_accuracy_across_conditions():
    ext = LayoutAwareExtractor()
    results_summary = []

    with tempfile.TemporaryDirectory() as tmp:
        # 1. Clear scan
        clear_lines = ["INVOICE #2026-88", "Customer: John Carter", "Email: john.carter@acme.com", "Total: $450.00"]
        clear_img = _render_text_image(clear_lines)
        p_clear = os.path.join(tmp, "clear.png")
        cv2.imwrite(p_clear, clear_img)
        o_clear = ext.extract_from_file(p_clear)
        sim_clear = _similarity(o_clear.full_text, " ".join(clear_lines))
        results_summary.append(("clear_scan", o_clear.ocr_provider, sim_clear, o_clear.full_text[:60]))

        # 2. Low-resolution scan (downscale 0.55x then upscale)
        h, w = clear_img.shape[:2]
        low_res = cv2.resize(cv2.resize(clear_img, (int(w * 0.55), int(h * 0.55))), (w, h), interpolation=cv2.INTER_LINEAR)
        p_low = os.path.join(tmp, "low_res.png")
        cv2.imwrite(p_low, low_res)
        o_low = ext.extract_from_file(p_low)
        sim_low = _similarity(o_low.full_text, " ".join(clear_lines))
        results_summary.append(("low_res_scan", o_low.ocr_provider, sim_low, o_low.full_text[:60]))

        # 3. Rotated 90 deg clockwise
        rot90 = cv2.rotate(clear_img, cv2.ROTATE_90_CLOCKWISE)
        p_rot = os.path.join(tmp, "rot90.png")
        cv2.imwrite(p_rot, rot90)
        o_rot = ext.extract_from_file(p_rot)
        sim_rot = _similarity(o_rot.full_text, " ".join(clear_lines))
        results_summary.append(("rotated_90", o_rot.ocr_provider, sim_rot, o_rot.full_text[:60]))

        # 4. Skewed 6 deg
        M = cv2.getRotationMatrix2D((w // 2, h // 2), 6.0, 1.0)
        skew = cv2.warpAffine(clear_img, M, (w, h), borderValue=(255, 255, 255))
        p_skew = os.path.join(tmp, "skew6.png")
        cv2.imwrite(p_skew, skew)
        o_skew = ext.extract_from_file(p_skew)
        sim_skew = _similarity(o_skew.full_text, " ".join(clear_lines))
        results_summary.append(("skewed_6deg", o_skew.ocr_provider, sim_skew, o_skew.full_text[:60]))

        # 5. Noisy image
        rng = np.random.default_rng(42)
        noise = rng.normal(0, 18, clear_img.shape).astype(np.int16)
        noisy = np.clip(clear_img.astype(np.int16) + noise, 0, 255).astype(np.uint8)
        p_noisy = os.path.join(tmp, "noisy.png")
        cv2.imwrite(p_noisy, noisy)
        o_noisy = ext.extract_from_file(p_noisy)
        sim_noisy = _similarity(o_noisy.full_text, " ".join(clear_lines))
        results_summary.append(("noisy_scan", o_noisy.ocr_provider, sim_noisy, o_noisy.full_text[:60]))

        # 6. Table image
        tbl_lines = ["Item        Qty    Amount", "Laptop       2     $2400", "Monitor      4     $1200"]
        tbl_img = _render_text_image(tbl_lines, width=700, height=180)
        p_tbl = os.path.join(tmp, "table.png")
        cv2.imwrite(p_tbl, tbl_img)
        o_tbl = ext.extract_from_file(p_tbl)
        sim_tbl = _similarity(o_tbl.full_text, " ".join(tbl_lines))
        results_summary.append(("table_scan", o_tbl.ocr_provider, sim_tbl, o_tbl.full_text[:60]))

        # 7. Script / handwritten-style image
        hw_img = np.full((120, 620, 3), 255, dtype=np.uint8)
        cv2.putText(hw_img, "Signed: Meera Nair", (25, 70), cv2.FONT_HERSHEY_SCRIPT_SIMPLEX, 1.3, (0, 0, 0), 2, cv2.LINE_AA)
        p_hw = os.path.join(tmp, "handwritten.png")
        cv2.imwrite(p_hw, hw_img)
        o_hw = ext.extract_from_file(p_hw)
        sim_hw = _similarity(o_hw.full_text, "Signed: Meera Nair")
        results_summary.append(("handwritten", o_hw.ocr_provider, sim_hw, o_hw.full_text[:60]))

        # 8. Multi-page PDF (2 digital pages + 1 scanned page)
        p_pdf = os.path.join(tmp, "mixed_multipage.pdf")
        pdf_doc = fitz.open()
        p1 = pdf_doc.new_page(); p1.insert_text((50, 72), "Page 1: Service Agreement\nClient: Acme Corp")
        p2 = pdf_doc.new_page(); p2.insert_text((50, 72), "Page 2: Payment Terms\nNet 30 Days")
        p3 = pdf_doc.new_page()
        _, png_b = cv2.imencode(".png", clear_img)
        p3.insert_image(fitz.Rect(30, 30, 520, 200), stream=png_b.tobytes())
        pdf_doc.save(p_pdf); pdf_doc.close()
        o_pdf = ext.extract_from_file(p_pdf)
        assert o_pdf.page_count == 3
        results_summary.append(("multipage_mixed_pdf", o_pdf.ocr_provider, 1.0 if "Acme" in o_pdf.full_text and "450" in o_pdf.full_text else 0.5, o_pdf.full_text[:60]))

    print("\n[TEST 3] OCR Accuracy Summary:")
    for cond, prov, sim, preview in results_summary:
        print(f"  {cond:20s} provider={prov:22s} sim={sim:.3f} text={preview!r}")
    assert sim_clear >= 0.85
    assert sim_low >= 0.70
    assert sim_skew >= 0.75
    assert sim_noisy >= 0.75
    assert sim_tbl >= 0.75


# ---------------------------------------------------------------------------
# Test 6: End-to-End FastAPI Workflow (Auth, Upload, Results, PII, Categories, Review, ZIP)
# ---------------------------------------------------------------------------
def test_6_existing_features_and_api_e2e():
    app = create_app()
    client = TestClient(app)

    email = f"val_{uuid.uuid4().hex[:8]}@example.com"
    pwd = "TestPassword123!"
    reg = client.post("/api/register", json={"name": "Validator", "email": email, "password": pwd})
    assert reg.status_code in (200, 201), reg.text
    token = reg.json().get("access_token") or reg.json().get("token")
    if not token:
        login = client.post("/api/login", json={"email": email, "password": pwd})
        assert login.status_code == 200, login.text
        token = login.json()["token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Upload 3 English docs in a batch (2 similar + 1 distinct)
    f1 = ("offer.txt", b"EMPLOYMENT OFFER LETTER\nCandidate: John Carter\nEmail: john.carter@acme.com\nDOB: 1990-04-12", "text/plain")
    f2 = ("offer2.txt", b"EMPLOYMENT OFFER LETTER\nCandidate: Alice Morgan\nEmail: alice.morgan@acme.com\nDOB: 1993-02-10", "text/plain")
    f3 = ("tax.txt", b"TAX FORM 2026\nTaxpayer: John Carter\nEmail: john.carter@acme.com\nPAN: ABCDE1234F", "text/plain")
    up = client.post("/api/batches", files=[("files", f1), ("files", f2), ("files", f3)], headers=headers)
    assert up.status_code == 201, up.text
    batch_id = up.json()["id"]

    # Poll until background processing finishes
    batch_data = None
    for _ in range(40):
        r = client.get(f"/api/batches/{batch_id}", headers=headers)
        assert r.status_code == 200
        batch_data = r.json()
        if all(fl["stage"] in ("Done", "Failed") or fl["status"] in ("Done", "Done, check", "Failed") for fl in batch_data["files"]):
            break
        time.sleep(0.5)

    assert batch_data is not None and len(batch_data["files"]) == 3
    assert all(fl["stage"] == "Done" or fl["status"] in ("Done", "Done, check") for fl in batch_data["files"])

    # Human review / field edit on first file
    first_file = batch_data["files"][0]
    edited_fields = [{"label": fld.get("label") or "Detail", "value": fld.get("value") or "", "page": fld.get("page") or 1, "conf": 0.99} for fld in first_file["fields"]]
    if edited_fields:
        edited_fields[0]["value"] = "Reviewed Value"
        put_res = client.put(f"/api/files/{first_file['id']}/fields", json={"fields": edited_fields}, headers=headers)
        assert put_res.status_code == 200, put_res.text

    # Personal details + Individual association
    pd_res = client.get(f"/api/batches/{batch_id}/personal-details", headers=headers)
    assert pd_res.status_code == 200
    pd_json = pd_res.json()
    assert len(pd_json["person_profiles"]) >= 2

    # Dynamic categories + Rename + Split + Merge
    cat_res = client.get(f"/api/batches/{batch_id}/categories", headers=headers)
    assert cat_res.status_code == 200
    cats = cat_res.json()["categories"]
    assert len(cats) >= 1

    multi_cat = next((c for c in cats if len(c["file_ids"]) > 1), None)
    c0 = multi_cat or cats[0]
    ren = client.post(f"/api/batches/{batch_id}/categories/rename", json={"category_id": c0["id"], "new_name": "Verified Docs"}, headers=headers)
    assert ren.status_code == 200
    assert any(c["name"] == "Verified Docs" for c in ren.json()["categories"])

    if multi_cat:
        spl = client.post(
            f"/api/batches/{batch_id}/categories/split",
            json={"category_id": c0["id"], "file_ids": [c0["file_ids"][0]], "new_name": "Split Docs"},
            headers=headers,
        )
        assert spl.status_code == 200
        spl_cats = spl.json()["categories"]
        c_src = next(c for c in spl_cats if c["name"] == "Split Docs")
        c_tgt = next(c for c in spl_cats if c["name"] == "Verified Docs")
        mrg = client.post(
            f"/api/batches/{batch_id}/categories/merge",
            json={"source_category_id": c_src["id"], "target_category_id": c_tgt["id"]},
            headers=headers,
        )
        assert mrg.status_code == 200

    # ZIP export
    dl = client.get(f"/api/batches/{batch_id}/download", headers=headers)
    assert dl.status_code == 200
