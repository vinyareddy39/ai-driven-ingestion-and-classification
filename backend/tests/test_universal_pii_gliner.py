"""Synthetic multi-format, multi-person PII precision/recall evaluation for HybridPIIExtractor + GLiNER."""

from __future__ import annotations

from app.core.extraction.gliner_provider import GLiNERProvider
from app.core.extraction.pii_extractor import HybridPIIExtractor
from app.core.personal_details import _normalize_category


SYNTHETIC_EVAL_DOCS = [
    {
        "name": "mixed_registration_regression",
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
                "Address: 14 Lakeview Road, Bengaluru\n\n"
                "Emergency contact: Mahesh Kulkarni\n"
                "Relationship to applicant: Father\n"
                "Phone: +91 90000 91012\n\n"
                "Doctor: Farah Siddiqui\n"
                "Designation: Senior Consultant\n"
                "Clinic location: 88 Wellness Avenue, Pune\n"
                "Correspondence Address: same as above\n"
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
            {"label": "Address", "value": "14 Lakeview Road, Bengaluru", "page": 1},
            {"label": "Emergency contact", "value": "Mahesh Kulkarni", "page": 1},
            {"label": "Relationship to applicant", "value": "Father", "page": 1},
            {"label": "Phone", "value": "+91 90000 91012", "page": 1},
            {"label": "Doctor", "value": "Farah Siddiqui", "page": 1},
            {"label": "Designation", "value": "Senior Consultant", "page": 1},
            {"label": "Clinic location", "value": "88 Wellness Avenue, Pune", "page": 1},
            {"label": "Correspondence Address", "value": "same as above", "page": 1},
        ],
        "expected_pii": {
            "Kavya Narayan",
            "Kavya N. Rao",
            "ABCDE4321K",
            "CTR-2048",
            "kavya.narayan@okicici",
            "kavya.narayan@example.test",
            "+91 98765 01021",
            "Mahesh Kulkarni",
            "Father",
            "+91 90000 91012",
            "Farah Siddiqui",
            "Senior Consultant",
            "88 Wellness Avenue, Pune",
        },
        "forbidden_non_pii": set(),
        "expected_categories": {
            "kavya.narayan@okicici": "Financial",
            "kavya.narayan@example.test": "Contact",
            "ABCDE4321K": "IDs",
            "CTR-2048": "IDs",
            "Senior Consultant": "Employment",
            "88 Wellness Avenue, Pune": "Address",
        },
        "expected_person_links": {
            "+91 90000 91012": "Mahesh Kulkarni",
            "Father": "Mahesh Kulkarni",
            "88 Wellness Avenue, Pune": "Farah Siddiqui",
        },
    },
    {
        "name": "service_and_incident_regression",
        "pages": {
            1: (
                "SERVICE AND INCIDENT REPORT\n"
                "Customer name: Latha Rao\n"
                "Customer ref: CUST-7741\n"
                "Card ending 4321\n\n"
                "Technician: P. Ramesh\n"
                "Phone: +91 98800 11223\n"
                "Invoice Total: $450.00\n"
                "Invoice Date: 15-Dec-2026\n"
            )
        },
        "fields": [
            {"label": "Customer name", "value": "Latha Rao", "page": 1},
            {"label": "Customer ref", "value": "CUST-7741", "page": 1},
            {"label": "Technician", "value": "P. Ramesh", "page": 1},
            {"label": "Phone", "value": "+91 98800 11223", "page": 1},
        ],
        "expected_pii": {
            "Latha Rao",
            "CUST-7741",
            "Card ending 4321",
            "P. Ramesh",
            "+91 98800 11223",
        },
        "forbidden_non_pii": {"$450.00", "15-Dec-2026"},
        "expected_categories": {
            "CUST-7741": "IDs",
            "Card ending 4321": "Financial",
        },
        "expected_person_links": {
            "+91 98800 11223": "P. Ramesh",
        },
    },
    {
        "name": "visitor_register_regression",
        "pages": {
            1: (
                "VISITOR REGISTER\n"
                "Visitor name: Rohan Mehta\n"
                "Vehicle registration: KA-01-AB-1234\n\n"
                "Recipient name: Ayesha Khan\n"
                "Recipient ref: EMP-9021\n"
                "Professional role: Security Manager\n"
                "Work email: ayesha.khan@example.test\n"
                "Direct phone: +91 97700 44556\n"
            ),
            2: (
                "Page 2 Footnote: Verified by authorized signatory Vikram Test.\n"
                "IFSC: SBIN0001234\n"
            ),
        },
        "fields": [
            {"label": "Visitor name", "value": "Rohan Mehta", "page": 1},
            {"label": "Vehicle registration", "value": "KA-01-AB-1234", "page": 1},
            {"label": "Recipient name", "value": "Ayesha Khan", "page": 1},
            {"label": "Recipient ref", "value": "EMP-9021", "page": 1},
            {"label": "Professional role", "value": "Security Manager", "page": 1},
            {"label": "Work email", "value": "ayesha.khan@example.test", "page": 1},
            {"label": "Direct phone", "value": "+91 97700 44556", "page": 1},
        ],
        "expected_pii": {
            "Rohan Mehta",
            "KA-01-AB-1234",
            "Ayesha Khan",
            "EMP-9021",
            "Security Manager",
            "ayesha.khan@example.test",
            "+91 97700 44556",
            "Vikram Test",
            "SBIN0001234",
        },
        "forbidden_non_pii": set(),
        "expected_categories": {
            "KA-01-AB-1234": "IDs",
            "EMP-9021": "IDs",
            "Security Manager": "Employment",
            "ayesha.khan@example.test": "Contact",
            "SBIN0001234": "Financial",
        },
        "expected_person_links": {
            "ayesha.khan@example.test": "Ayesha Khan",
            "+91 97700 44556": "Ayesha Khan",
            "Security Manager": "Ayesha Khan",
        },
    },
]


def _norm(s: str) -> str:
    return " ".join((s or "").strip().lower().split())


def test_universal_pii_precision_recall_evaluation():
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

            for val_k, exp_cat in (doc.get("expected_categories") or {}).items():
                if _norm(val_k) == _norm(str(p.get("value") or "")):
                    if p.get("personal_category") != exp_cat:
                        wrong_cat += 1

            for val_k, exp_person in (doc.get("expected_person_links") or {}).items():
                if _norm(val_k) == _norm(str(p.get("value") or "")):
                    if p.get("associated_person") != exp_person:
                        wrong_assoc += 1

        # Page 2 SBIN0001234 in visitor_register must not be wrongly linked to Rohan Mehta
        if doc["name"] == "visitor_register_regression":
            for p in personal:
                if _norm(str(p.get("value") or "")) == "sbin0001234":
                    if p.get("associated_person") == "Rohan Mehta":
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
    assert recall >= 0.95, f"Recall too low: {recall:.3f}"
    assert f1 >= 0.95, f"F1 too low: {f1:.3f}"
