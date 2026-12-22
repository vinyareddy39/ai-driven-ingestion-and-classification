"""Synthetic multi-format, multi-person PII precision/recall evaluation for HybridPIIExtractor + GLiNER."""

from __future__ import annotations

from app.core.extraction.gliner_provider import GLiNERProvider
from app.core.extraction.pii_extractor import HybridPIIExtractor
from app.core.personal_details import _normalize_category


SYNTHETIC_EVAL_DOCS = [
    {
        "name": "employee_form",
        "pages": {
            1: (
                "EMPLOYEE INFORMATION FORM\n"
                "Employee Name: Kiran Demo\n"
                "Employee ID: EMP-TEST-509\n"
                "Department: Information Technology\n"
                "Joining Date: 01-Nov-2026\n"
                "Email: kiran.demo@example.test\n"
                "Phone: +91 91234 56780\n"
                "PAN: PQRSX6789L\n"
                "Address: 12 Example Road, Demo Nagar, Hyderabad, Telangana\n"
                "Emergency Contact Name: Meera Demo\n"
                "Emergency Contact Phone: +91 90000 33344\n"
            )
        },
        "fields": [
            {"label": "Employee Name", "value": "Kiran Demo", "page": 1},
            {"label": "Employee ID", "value": "EMP-TEST-509", "page": 1},
            {"label": "Department", "value": "Information Technology", "page": 1},
            {"label": "Joining Date", "value": "01-Nov-2026", "page": 1},
            {"label": "Email", "value": "kiran.demo@example.test", "page": 1},
            {"label": "Phone", "value": "+91 91234 56780", "page": 1},
            {"label": "PAN", "value": "PQRSX6789L", "page": 1},
            {"label": "Address", "value": "12 Example Road, Demo Nagar, Hyderabad, Telangana", "page": 1},
            {"label": "Emergency Contact Name", "value": "Meera Demo", "page": 1},
            {"label": "Emergency Contact Phone", "value": "+91 90000 33344", "page": 1},
        ],
        "expected_pii": {
            "Kiran Demo",
            "EMP-TEST-509",
            "kiran.demo@example.test",
            "+91 91234 56780",
            "PQRSX6789L",
            "12 Example Road, Demo Nagar, Hyderabad, Telangana",
            "Meera Demo",
            "+91 90000 33344",
        },
        "forbidden_non_pii": {"Information Technology", "01-Nov-2026", "Employee Name", "Employee ID", "Department", "Joining Date"},
        "expected_categories": {},
    },
    {
        "name": "mixed_registration_and_upi",
        "pages": {
            1: (
                "REGISTRATION AND ACCESS RECORD\n"
                "Full name: Kavya Narayan\n"
                "Also known as: Kavya N. Rao\n"
                "Tax identifier: ABCDE4321K\n"
                "Contractor code: CTR-2048\n"
                "UPI ID: kavya.narayan@okicici\n"
                "Personal email: kavya.narayan@example.test\n"
                "Mobile: +91 98765 01021\n"
            )
        },
        "fields": [
            {"label": "Full name", "value": "Kavya Narayan", "page": 1},
            {"label": "Also known as", "value": "Kavya N. Rao", "page": 1},
            {"label": "Tax identifier", "value": "ABCDE4321K", "page": 1},
            {"label": "Contractor code", "value": "CTR-2048", "page": 1},
            {"label": "UPI ID", "value": "kavya.narayan@okicici", "page": 1},
            {"label": "Personal email", "value": "kavya.narayan@example.test", "page": 1},
            {"label": "Mobile", "value": "+91 98765 01021", "page": 1},
        ],
        "expected_pii": {
            "Kavya Narayan",
            "Kavya N. Rao",
            "ABCDE4321K",
            "CTR-2048",
            "kavya.narayan@okicici",
            "kavya.narayan@example.test",
            "+91 98765 01021",
        },
        "forbidden_non_pii": set(),
        "expected_categories": {
            "kavya.narayan@okicici": "Financial",
            "kavya.narayan@example.test": "Contact",
            "ABCDE4321K": "IDs",
            "CTR-2048": "IDs",
        },
    },
    {
        "name": "multi_person_paragraph_and_signature",
        "pages": {
            1: (
                "Applicant Arjun Sample (a.k.a. Arjun S.), residing at 44 Cedar Lane, Austin, TX 78701, "
                "submitted passport A1234567 and can be reached at arjun.sample@example.test or +1 512 555 0192.\n"
                "Guardian: Priya Sample\n"
            ),
            2: (
                "Page 2 Footnote: Verified by authorized signatory Vikram Test.\n"
                "IFSC: SBIN0001234\n"
                "Invoice Total: $450.00\n"
                "Invoice Date: 15-Dec-2026\n"
            ),
        },
        "fields": [],
        "expected_pii": {
            "Arjun Sample",
            "Arjun S.",
            "arjun.sample@example.test",
            "+1 512 555 0192",
            "Priya Sample",
            "Vikram Test",
            "SBIN0001234",
        },
        "forbidden_non_pii": {"$450.00", "15-Dec-2026"},
        "expected_categories": {
            "SBIN0001234": "Financial",
        },
    },
]


def _norm(s: str) -> str:
    return " ".join((s or "").strip().lower().split())


def test_universal_pii_precision_recall_evaluation():
    # Ensure ID document references are categorized as IDs, not Relationships, and UPI as Financial
    assert _normalize_category("Relationships", "Identity document reference", True) == "IDs"
    assert _normalize_category("Contact", "UPI Handle", True) == "Financial"

    extractor = HybridPIIExtractor()
    tp = 0
    fp = 0
    fn = 0
    dup_count = 0
    wrong_cat = 0
    wrong_assoc = 0

    for doc in SYNTHETIC_EVAL_DOCS:
        res = extractor.extract_and_enrich(
            existing_fields=doc["fields"],
            full_text="",
            ocr_result=None,
            document_id=doc["name"],
            ocr_provider="paddleocr",
            ocr_confidence=0.94,
            pages_text=doc["pages"],
        )
        personal = res["personal_fields"]
        extracted_vals = [_norm(str(p.get("value") or "")) for p in personal]
        expected_norm = {_norm(v) for v in doc["expected_pii"]}
        forbidden_norm = {_norm(v) for v in doc["forbidden_non_pii"]}

        seen_rv = set()
        for p in personal:
            rv = (p.get("role", "owner"), _norm(str(p.get("value") or "")))
            if rv in seen_rv:
                dup_count += 1
            seen_rv.add(rv)

            # Check expected categories
            for val_k, exp_cat in (doc.get("expected_categories") or {}).items():
                if _norm(val_k) == _norm(str(p.get("value") or "")):
                    if p.get("personal_category") != exp_cat:
                        wrong_cat += 1

        # In multi_person doc, page 2 SBIN0001234 is not preceded by an owner on page 2 -> must not be wrongly linked to Arjun Sample
        if doc["name"] == "multi_person_paragraph_and_signature":
            for p in personal:
                if _norm(str(p.get("value") or "")) == "sbin0001234":
                    if p.get("associated_person") == "Arjun Sample":
                        wrong_assoc += 1

        for exp in expected_norm:
            if any(exp == ev or exp in ev or ev in exp for ev in extracted_vals):
                tp += 1
            else:
                fn += 1

        for ev in extracted_vals:
            if ev in forbidden_norm:
                fp += 1

        if 2 in doc["pages"]:
            p2_items = [p for p in personal if p.get("page") == 2]
            assert len(p2_items) >= 1, f"Expected page 2 PII items in {doc['name']}"

        for p in personal:
            assert "detection_confidence" in p
            assert "classification_confidence" in p
            assert "evidence" in p
            assert p["evidence"]["ocr_confidence"] == 0.94

    precision = tp / max(1, tp + fp)
    recall = tp / max(1, tp + fn)
    f1 = (2 * precision * recall) / max(1e-9, precision + recall)

    print(
        f"\n[EVALUATION] TP={tp} FP={fp} FN={fn} Dups={dup_count} "
        f"WrongCat={wrong_cat} WrongAssoc={wrong_assoc} "
        f"Precision={precision:.3f} Recall={recall:.3f} F1={f1:.3f} "
        f"GLiNER_loaded={GLiNERProvider.get_singleton().is_loaded()}"
    )
    assert fp == 0, f"Forbidden non-PII detected as PII (FP={fp})"
    assert dup_count == 0, f"Duplicate PII records found (Dups={dup_count})"
    assert wrong_cat == 0, f"Incorrect category assignments (WrongCat={wrong_cat})"
    assert wrong_assoc == 0, f"Incorrect person associations (WrongAssoc={wrong_assoc})"
    assert recall >= 0.90, f"Recall too low: {recall:.3f}"
    assert f1 >= 0.90, f"F1 too low: {f1:.3f}"
