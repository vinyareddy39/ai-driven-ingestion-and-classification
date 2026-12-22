"""Synthetic multi-format, multi-person PII precision/recall evaluation for HybridPIIExtractor + GLiNER."""

from __future__ import annotations

import os
from typing import Dict, List, Set

from app.core.extraction.gliner_provider import GLiNERProvider
from app.core.extraction.pii_extractor import HybridPIIExtractor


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
    },
]


def _norm(s: str) -> str:
    return " ".join((s or "").strip().lower().split())


def test_universal_pii_precision_recall_evaluation():
    extractor = HybridPIIExtractor()
    tp = 0
    fp = 0
    fn = 0
    dup_count = 0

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

        # Check duplicates (same normalized value in same role)
        seen_rv = set()
        for p in personal:
            rv = (p.get("role", "owner"), _norm(str(p.get("value") or "")))
            if rv in seen_rv:
                dup_count += 1
            seen_rv.add(rv)

        for exp in expected_norm:
            if any(exp == ev or exp in ev or ev in exp for ev in extracted_vals):
                tp += 1
            else:
                fn += 1

        for ev in extracted_vals:
            if ev in forbidden_norm:
                fp += 1

        # Verify page 2 entities retain page=2 when pages_text has 2 pages
        if 2 in doc["pages"]:
            p2_items = [p for p in personal if p.get("page") == 2]
            assert len(p2_items) >= 1, f"Expected page 2 PII items in {doc['name']}"

        # Verify separate confidences & metadata exist on every personal item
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
        f"Precision={precision:.3f} Recall={recall:.3f} F1={f1:.3f} "
        f"GLiNER_loaded={GLiNERProvider.get_singleton().is_loaded()}"
    )
    assert fp == 0, f"Forbidden non-PII detected as PII (FP={fp})"
    assert dup_count == 0, f"Duplicate PII records found (Dups={dup_count})"
    assert recall >= 0.85, f"Recall too low: {recall:.3f}"
    assert f1 >= 0.85, f"F1 too low: {f1:.3f}"
