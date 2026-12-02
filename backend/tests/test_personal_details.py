import os
import sys
import time
from unittest.mock import patch

import fitz
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.api.app import create_app
from app.core.personal_details import (
    _detect_repeating_boilerplate,
    _merge_multipage_results,
    _strip_boilerplate_from_page,
    deduplicate_personal_list,
    extract_all_fields_single_pass,
    extract_personal_items_from_tables,
    looks_garbled_text,
    mask_personal_value,
    validate_label_value_consistency,
    validate_single_pass_fields,
    verify_personal_values_against_image,
)
from app.models.db import init_db


def test_label_meaning_and_no_invented_values():
    pages_text = {
        1: (
            "Applicant Name: Elena Vance\n"
            "Phone: (512) 555-0147\n"
            "Applied Job Title: Senior ML Engineer\n"
        )
    }
    raw_fields = [
        {"label": "Applicant Name", "value": "Elena Vance", "is_personal": True, "personal_category": "Identity", "confidence": 0.99, "page": 1},
        # Catch-all labels should be dropped (unless personal 'Name' -> 'Full Name')
        {"label": "Heading", "value": "Application", "is_personal": False, "confidence": 0.9, "page": 1},
        {"label": "Title", "value": "Senior ML Engineer", "is_personal": False, "confidence": 0.9, "page": 1},
        # Placeholder / invented values must be dropped
        {"label": "Email", "value": "Not found", "is_personal": True, "confidence": 0.9, "page": 1},
        {"label": "SSN", "value": "Missing", "is_personal": True, "confidence": 0.9, "page": 1},
        {"label": "Email", "value": "fake@invented.com", "is_personal": True, "confidence": 0.9, "page": 1},
        # Value equal to its own label must be dropped
        {"label": "Phone", "value": "Phone", "is_personal": True, "confidence": 0.9, "page": 1},
    ]
    cleaned = validate_single_pass_fields(raw_fields, pages_text)
    assert len(cleaned) == 1
    assert cleaned[0]["label"] == "Applicant Name"
    assert cleaned[0]["value"] == "Elena Vance"


def test_line_items_stay_together_in_tables():
    invoice_text = {
        1: (
            "INVOICE\nInvoice No: INV-100\n"
            "A4 Copier Paper 50 4.00 200.00\n"
            "Ballpoint Pens 20 6.50 130.00\n"
            "TOTAL: 330.00\n"
        )
    }
    mocked_llm = {
        "fields": [
            {"label": "Invoice No", "value": "INV-100", "is_personal": False, "confidence": 0.99, "page": 1},
            {"label": "TOTAL", "value": "330.00", "is_personal": False, "confidence": 0.99, "page": 1},
        ],
        "tables": [
            {
                "headers": ["Item", "Qty", "Unit Price", "Amount"],
                "rows": [
                    {"Item": "A4 Copier Paper", "Qty": "50", "Unit Price": "4.00", "Amount": "200.00"},
                    {"Item": "Ballpoint Pens", "Qty": "20", "Unit Price": "6.50", "Amount": "130.00"},
                ],
                "page": 1,
            }
        ],
    }
    with patch("app.core.personal_details._call_groq_json", return_value=mocked_llm):
        res = extract_all_fields_single_pass(invoice_text)
    assert len(res["tables"]) == 1
    assert len(res["tables"][0]["rows"]) == 2
    assert all(not f["is_personal"] for f in res["fields"])


def test_personal_vs_non_personal_classification():
    pages_text = {
        1: (
            "Full Name: Priya Raman\n"
            "Date of Birth: 14 March 1991\n"
            "Job Title: Data Analyst\n"
            "Start Date: 01 December 2026\n"
            "Skills: Python, SQL\n"
            "Employer: Northwind Traders\n"
            "Diagnosis: Mild Asthma\n"
            "UPI ID: priya@okaxis\n"
        )
    }
    raw_fields = [
        {"label": "Full Name", "value": "Priya Raman", "is_personal": True, "personal_category": "Identity", "confidence": 0.99, "page": 1},
        {"label": "Date of Birth", "value": "14 March 1991", "is_personal": True, "personal_category": "Identity", "confidence": 0.99, "page": 1},
        # Even if model mistakenly marks Job Title / Start Date / Skills / Employer as personal, validator enforces non-personal
        {"label": "Job Title", "value": "Data Analyst", "is_personal": True, "personal_category": "Identity", "confidence": 0.95, "page": 1},
        {"label": "Start Date", "value": "01 December 2026", "is_personal": True, "personal_category": "Identity", "confidence": 0.95, "page": 1},
        {"label": "Skills", "value": "Python, SQL", "is_personal": True, "personal_category": "Identity", "confidence": 0.95, "page": 1},
        {"label": "Employer", "value": "Northwind Traders", "is_personal": True, "personal_category": "Identity", "confidence": 0.95, "page": 1},
        {"label": "Diagnosis", "value": "Mild Asthma", "is_personal": True, "personal_category": "Health", "confidence": 0.98, "page": 1},
        {"label": "UPI ID", "value": "priya@okaxis", "is_personal": True, "personal_category": "Financial", "confidence": 0.98, "page": 1},
    ]
    cleaned = validate_single_pass_fields(raw_fields, pages_text)
    by_lbl = {f["label"]: f for f in cleaned}
    assert by_lbl["Full Name"]["is_personal"] is True
    assert by_lbl["Date of Birth"]["is_personal"] is True
    assert by_lbl["Diagnosis"]["is_personal"] is True
    assert by_lbl["UPI ID"]["is_personal"] is True
    assert by_lbl["Job Title"]["is_personal"] is False
    assert by_lbl["Start Date"]["is_personal"] is False
    assert by_lbl["Skills"]["is_personal"] is False
    assert by_lbl["Employer"]["is_personal"] is False


def test_deduplication_and_masking():
    pages_text = {
        1: (
            "Phone: (512) 555-0147\n"
            "Email: priya@example.com\n"
            "DOB: 14/03/1991\n"
            "Home Address: 22 Lake View Street, Austin, TX 78701\n"
            "SSN: 987-65-4321\n"
            "Password: MySecretPassword1\n"
            "Diagnosis: Hypertension\n"
        )
    }
    raw_fields = [
        {"label": "Phone", "value": "(512) 555-0147", "is_personal": True, "personal_category": "Contact", "confidence": 0.80, "page": 1},
        {"label": "Phone", "value": "(512) 555-0147", "is_personal": True, "personal_category": "Contact", "confidence": 0.98, "page": 1},
        {"label": "Email", "value": "priya@example.com", "is_personal": True, "personal_category": "Contact", "confidence": 0.99, "page": 1},
        {"label": "DOB", "value": "14/03/1991", "is_personal": True, "personal_category": "Identity", "confidence": 0.99, "page": 1},
        {"label": "Home Address", "value": "22 Lake View Street, Austin, TX 78701", "is_personal": True, "personal_category": "Address", "confidence": 0.99, "page": 1},
        {"label": "SSN", "value": "987-65-4321", "is_personal": True, "personal_category": "IDs", "confidence": 0.99, "page": 1},
        {"label": "Password", "value": "MySecretPassword1", "is_personal": True, "personal_category": "Credentials", "confidence": 0.99, "page": 1},
        {"label": "Diagnosis", "value": "Hypertension", "is_personal": True, "personal_category": "Health", "confidence": 0.99, "page": 1},
    ]
    cleaned = validate_single_pass_fields(raw_fields, pages_text)
    assert len(cleaned) == 8  # duplicate Phone kept in extracted fields
    deduped = deduplicate_personal_list(cleaned)
    assert len(deduped) == 7  # duplicate Phone counted once in personal list, higher confidence kept
    by_lbl = {f["label"]: f for f in deduped}
    assert by_lbl["Phone"]["confidence"] == 0.98
    assert by_lbl["Phone"]["masked_value"] == "(***) ***-0147"
    assert by_lbl["Email"]["masked_value"] == "p****@e******.com"
    assert by_lbl["DOB"]["masked_value"] == "**/**/****"
    assert "22 Lake View Street" not in by_lbl["Home Address"]["masked_value"]
    assert by_lbl["SSN"]["masked_value"] == "***-**-4321"
    assert by_lbl["Password"]["masked_value"] == "*" * len("MySecretPassword1")
    assert by_lbl["Diagnosis"]["masked_value"] == "*" * len("Hypertension")


def test_manual_additions_and_reprocessing_survival(tmp_path):
    db_path = tmp_path / "pd_overrides.db"
    os.environ["DATABASE_URL"] = f"sqlite:///{db_path}"
    init_db(os.environ["DATABASE_URL"])
    app = create_app()
    client = TestClient(app)

    client.post("/api/register", json={"name": "User O", "email": "usero@test.com", "password": "Password123!"})
    tok = client.post("/api/login", json={"email": "usero@test.com", "password": "Password123!"}).json()["token"]
    h = {"Authorization": f"Bearer {tok}"}

    b_id = client.post("/api/batches", json={"name": "Override Batch"}, headers=h).json()["id"]
    pdf_path = tmp_path / "doc.pdf"
    d = fitz.open()
    d.new_page().insert_text((50, 60), "Full Name: Priya Raman\nWork Phone: (512) 555-0100")
    d.save(str(pdf_path))
    d.close()

    with open(pdf_path, "rb") as f:
        up = client.post(f"/api/batches/{b_id}/files", files={"files": ("doc.pdf", f, "application/pdf")}, headers=h)
    assert up.status_code in (200, 201)
    file_id = client.get(f"/api/batches/{b_id}", headers=h).json()["files"][0]["id"]

    for _ in range(30):
        st = client.get(f"/api/batches/{b_id}", headers=h).json()
        if all(fl.get("status") not in ("Queued", "Processing", "Uploaded", "Reading", "Waiting") for fl in st.get("files", [])):
            break
        time.sleep(0.25)

    # Mark an extracted field as personal
    assert client.post(
        f"/api/files/{file_id}/personal-details/mark",
        json={"label": "Work Phone", "value": "(512) 555-0100", "is_personal": True},
        headers=h,
    ).status_code == 200

    # Add a missed detail
    r_add = client.post(
        f"/api/files/{file_id}/personal-details/add",
        json={"label": "Emergency Contact", "value": "Arun Raman"},
        headers=h,
    )
    assert r_add.status_code == 200
    assert r_add.json()["deduplicated"] is False
    ov_id = r_add.json()["override_id"]

    # Re-upload exact same file into a new batch -> user changes survive via sha256!
    b2_id = client.post("/api/batches", json={"name": "Reupload Batch"}, headers=h).json()["id"]
    with open(pdf_path, "rb") as f:
        client.post(f"/api/batches/{b2_id}/files", files={"files": ("doc.pdf", f, "application/pdf")}, headers=h)
    pd2 = client.get(f"/api/batches/{b2_id}/personal-details", headers=h).json()
    pd2_labels = {it["label"] for it in pd2["files"][0]["items"]}
    assert "Work Phone" in pd2_labels
    assert "Emergency Contact" in pd2_labels

    # Edit and delete
    assert client.put(
        f"/api/files/{file_id}/personal-details/{ov_id}",
        json={"label": "Emergency Contact Name", "value": "Arun Raman"},
        headers=h,
    ).status_code == 200
    assert client.delete(f"/api/files/{file_id}/personal-details/{ov_id}", headers=h).status_code == 200


def test_label_vs_value_type_consistency_and_untruncated_values():
    # Document's own wording is preserved (never rewritten or shortened)
    assert validate_label_value_consistency("Contact", "alice@example.com") == "Contact"
    assert validate_label_value_consistency("Mobile", "+1 (650) 555-0183") == "Mobile"
    assert validate_label_value_consistency("Teléfono Personal", "+34 612 345 678") == "Teléfono Personal"
    assert validate_label_value_consistency("Birthday", "14 March 1991") == "Birthday"
    assert validate_label_value_consistency("Date of Birth", "14 March 1991") == "Date of Birth"
    # Contradictions or missing labels are fixed
    assert validate_label_value_consistency("Address", "(512) 555-0147") == "Phone"
    assert validate_label_value_consistency("", "alice@example.com") == "Email"
    assert validate_label_value_consistency("Phone", "14 March 1991") == "Date"

    pages_text = {
        1: (
            "Phone: (512) 555-0147\n"
            "Home Address: 22 Lake View Street, Apartment 4B, Austin, TX 78701\n"
        )
    }
    raw_fields = [
        {"label": "Address", "value": "(512) 555-0147", "is_personal": True, "personal_category": "Address", "confidence": 0.99, "page": 1},
        {"label": "Home Address", "value": "22 Lake View Street, Apartment 4B, Austin, TX 78701", "is_personal": True, "personal_category": "Address", "confidence": 0.99, "page": 1},
    ]
    cleaned = validate_single_pass_fields(raw_fields, pages_text)
    by_lbl = {f["label"]: f for f in cleaned}
    assert by_lbl["Phone"]["value"] == "(512) 555-0147"
    assert by_lbl["Phone"]["personal_category"] == "Contact"
    assert by_lbl["Home Address"]["value"] == "22 Lake View Street, Apartment 4B, Austin, TX 78701"


def test_no_pattern_only_flagging_for_lookalike_numbers():
    pages_text = {
        1: (
            "Part Serial: 987-65-4321\n"
            "SKU Code: 4111-2222-3333-4444\n"
            "Support Hotline: (800) 555-0199\n"
            "Order Number: PO-2026-88412\n"
        )
    }
    raw_fields = [
        {"label": "Part Serial", "value": "987-65-4321", "is_personal": False, "confidence": 0.99, "page": 1},
        {"label": "SKU Code", "value": "4111-2222-3333-4444", "is_personal": False, "confidence": 0.99, "page": 1},
        {"label": "Support Hotline", "value": "(800) 555-0199", "is_personal": False, "confidence": 0.99, "page": 1},
        {"label": "Order Number", "value": "PO-2026-88412", "is_personal": False, "confidence": 0.99, "page": 1},
    ]
    cleaned = validate_single_pass_fields(raw_fields, pages_text)
    assert len(cleaned) == 4
    assert all(f["is_personal"] is False for f in cleaned)


def test_noisy_lookalike_swaps_and_vision_verification(tmp_path):
    # Synthetic PNG so _render_page_images_b64 produces an image
    from PIL import Image
    img_p = tmp_path / "noisy.png"
    Image.new("RGB", (200, 100), (240, 240, 240)).save(str(img_p))

    fields = [
        {"label": "Personal Email", "value": "a1ice@mai1,com", "is_personal": True, "personal_category": "Contact", "is_sensitive": True, "page": 1, "confidence": 0.92, "review": False},
        {"label": "ID Number", "value": "A8CPD1234F", "is_personal": True, "personal_category": "IDs", "is_sensitive": True, "page": 1, "confidence": 0.92, "review": False},
        {"label": "Mobile", "value": "(555) 010.2000", "is_personal": True, "personal_category": "Contact", "is_sensitive": True, "page": 1, "confidence": 0.92, "review": False},
    ]
    vision_verified = [
        {"index": 0, "image_value": "alice@mail.com"},
        {"index": 1, "image_value": "ABCPD1234F"},
        {"index": 2, "image_value": "(555) 010-2000"},
    ]
    with patch("app.core.personal_details._call_gemini_verify_values", return_value=vision_verified):
        out = verify_personal_values_against_image(fields, str(img_p), page_condition="noisy, low contrast")

    assert out[0]["value"] == "alice@mail.com"
    assert out[0]["ocr_alternative"] == "OCR read: a1ice@mai1,com"
    assert out[0]["review"] is True
    assert out[1]["value"] == "ABCPD1234F"
    assert out[1]["ocr_alternative"] == "OCR read: A8CPD1234F"
    assert out[1]["review"] is True
    assert out[2]["value"] == "(555) 010-2000"
    assert out[2]["ocr_alternative"] == "OCR read: (555) 010.2000"
    assert out[2]["review"] is True
    assert looks_garbled_text("J0hn Sm|th", "Full Name", "Identity") is True


def test_account_holder_name_grouped_under_identity_and_all_sensitive_masked():
    pages_text = {
        1: (
            "Account Holder: Marcus Sterling\n"
            "Account Number: 482910394857\n"
            "IBAN: GB29NWBK60161331926819\n"
            "Date of Birth: 11 May 1984\n"
            "Diagnosis: Mild Hypertension\n"
        )
    }
    raw_fields = [
        {"label": "Account Holder", "value": "Marcus Sterling", "is_personal": True, "personal_category": "Financial", "confidence": 0.99, "page": 1},
        {"label": "Account Number", "value": "482910394857", "is_personal": True, "personal_category": "Financial", "confidence": 0.99, "page": 1},
        {"label": "IBAN", "value": "GB29NWBK60161331926819", "is_personal": True, "personal_category": "Financial", "confidence": 0.99, "page": 1},
        {"label": "Date of Birth", "value": "11 May 1984", "is_personal": True, "personal_category": "Identity", "confidence": 0.99, "page": 1},
        {"label": "Diagnosis", "value": "Mild Hypertension", "is_personal": True, "personal_category": "Health", "confidence": 0.99, "page": 1},
    ]
    cleaned = validate_single_pass_fields(raw_fields, pages_text)
    by_lbl = {f["label"]: f for f in cleaned}
    assert by_lbl["Account Holder"]["personal_category"] == "Identity"
    assert by_lbl["Account Number"]["personal_category"] == "Financial"
    assert by_lbl["IBAN"]["personal_category"] == "Financial"
    # Every sensitive row is masked by default
    for sens_lbl in ("Account Number", "IBAN", "Date of Birth", "Diagnosis"):
        assert by_lbl[sens_lbl]["is_sensitive"] is True
        assert by_lbl[sens_lbl]["masked_value"] != by_lbl[sens_lbl]["value"]


def test_multipage_merge_split_address_continuing_table_and_boilerplate():
    pages_text = {
        1: "CONFIDENTIAL HEADER (Page 1 of 3)\nResidential Address: 710 Willow Creek Drive,\nItem | Qty | Amount",
        2: "CONFIDENTIAL HEADER (Page 2 of 3)\nSan Diego, CA 92101\nItem | Qty | Amount",
        3: "CONFIDENTIAL HEADER (Page 3 of 3)\nClosing Note",
    }
    bp = _detect_repeating_boilerplate(pages_text)
    assert "confidential header" in bp
    assert "CONFIDENTIAL HEADER" not in _strip_boilerplate_from_page(pages_text[2], bp)

    page_outputs = {
        1: {
            "fields": [{"label": "Residential Address", "value": "710 Willow Creek Drive,", "personal_category": "Address", "is_sensitive": True, "confidence": 0.95, "page": 1}],
            "tables": [{"headers": ["Item", "Qty", "Amount"], "rows": [{"Item": "A", "Qty": "1", "Amount": "10"}], "page": 1}],
        },
        2: {
            "fields": [{"label": "Address", "value": "San Diego, CA 92101", "personal_category": "Address", "is_sensitive": True, "confidence": 0.95, "page": 2}],
            "tables": [{"headers": ["Item", "Qty", "Amount"], "rows": [{"Item": "B", "Qty": "2", "Amount": "20"}], "page": 2}],
        },
    }
    merged_fields, merged_tables = _merge_multipage_results(page_outputs, pages_text)
    assert len(merged_fields) == 1
    assert merged_fields[0]["value"] == "710 Willow Creek Drive, San Diego, CA 92101"
    assert len(merged_tables) == 1
    assert len(merged_tables[0]["rows"]) == 2


def test_compound_splitting_table_personal_cells_and_masking_rules():
    pages_text = {
        1: (
            "Primary Contact: Alice Green <alice.green@events.org>\n"
            "ID Type: Driving licence\n"
            "ID Number: DL-552019\n"
            "Address: 12 Pinehurst Road, London SW1A 1AA, UK\n"
            "Date de Naissance: 12/06/1992\n"
        )
    }
    raw_fields = [
        {"label": "Primary Contact", "value": "Alice Green <alice.green@events.org>", "is_personal": True, "confidence": 0.99, "page": 1},
        {"label": "ID Type", "value": "Driving licence", "is_personal": True, "personal_category": "IDs", "confidence": 0.99, "page": 1},
        {"label": "ID Number", "value": "DL-552019", "is_personal": True, "personal_category": "IDs", "confidence": 0.99, "page": 1},
        {"label": "Address", "value": "12 Pinehurst Road, London SW1A 1AA, UK", "is_personal": True, "personal_category": "Address", "confidence": 0.99, "page": 1},
        {"label": "Date de Naissance", "value": "12/06/1992", "is_personal": True, "personal_category": "Identity", "confidence": 0.99, "page": 1},
    ]
    cleaned = validate_single_pass_fields(raw_fields, pages_text)
    by_lbl = {f["label"]: f for f in cleaned}
    assert by_lbl["Primary Contact Name"]["value"] == "Alice Green"
    assert by_lbl["Primary Contact Name"]["added_by_app"] is True
    assert by_lbl["Primary Contact Name"]["original_label"] == "Primary Contact"
    assert by_lbl["Primary Contact Email"]["value"] == "alice.green@events.org"
    assert by_lbl["Primary Contact Name"]["person_group"] == "Alice Green"
    assert by_lbl["ID Type"]["is_sensitive"] is False
    assert by_lbl["ID Type"]["masked_value"] == "Driving licence"
    assert by_lbl["ID Number"]["is_sensitive"] is True
    assert by_lbl["Address"]["masked_value"] == "** ********* ****, London **** ***, UK"
    assert by_lbl["Date de Naissance"]["is_sensitive"] is True
    assert by_lbl["Date de Naissance"]["masked_value"] == "**/**/****"

    tables = [{
        "headers": ["Visitor Name", "Phone", "ID Number"],
        "rows": [{"Visitor Name": "Liam Carter", "Phone": "(312) 555-0111", "ID Number": "DL-10041"}],
        "page": 1,
    }]
    tbl_items = extract_personal_items_from_tables(tables, [])
    assert len(tbl_items) == 3
    assert all(it["person_group"] == "Liam Carter" for it in tbl_items)
