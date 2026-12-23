"""Optional Azure AI Language PII, Azure AI Document Intelligence, and Gemini structured PII providers."""

from __future__ import annotations

import json
import logging
import os
import re
import time
from typing import Any, Dict, List, Optional

import httpx

from app.core.settings import get_app_settings

logger = logging.getLogger("core.extraction.azure_ai")

_AZURE_PII_CATEGORY_MAP: Dict[str, str] = {
    "Person": "Identity",
    "PersonType": "Employment",
    "PhoneNumber": "Contact",
    "Email": "Contact",
    "Address": "Address",
    "URL": "Digital identifiers",
    "IPAddress": "Digital identifiers",
    "DateTime": "Identity",
    "Age": "Identity",
    "CreditCardNumber": "Financial",
    "InternationalBankingAccountNumber": "Financial",
    "SWIFTCode": "Financial",
    "ABARoutingNumber": "Financial",
    "USBankAccountNumber": "Financial",
    "INPermanentAccountNumber": "IDs",
    "INUniqueIdentificationNumber": "IDs",
    "USSocialSecurityNumber": "IDs",
    "USDriversLicenseNumber": "IDs",
    "PassportNumber": "IDs",
    "TaxIdentificationNumber": "IDs",
}


class AzureLanguagePIIProvider:
    """Optional Azure AI Language PII Recognition REST client."""

    @staticmethod
    def is_configured() -> bool:
        s = get_app_settings()
        return bool(s.AZURE_LANGUAGE_PII_ENABLED and (s.AZURE_LANGUAGE_ENDPOINT or "").strip() and (s.AZURE_LANGUAGE_KEY or "").strip())

    @staticmethod
    def detect_pii(text: str, language: str = "en") -> List[Dict[str, Any]]:
        if not AzureLanguagePIIProvider.is_configured() or not (text or "").strip():
            return []
        s = get_app_settings()
        endpoint = s.AZURE_LANGUAGE_ENDPOINT.rstrip("/")
        url = f"{endpoint}/language/:analyze-text?api-version=2023-04-01"
        headers = {
            "Ocp-Apim-Subscription-Key": s.AZURE_LANGUAGE_KEY.strip(),
            "Content-Type": "application/json",
        }

        chunk_size = 4800
        overlap = 200
        chunks: List[tuple[int, str]] = []
        idx = 0
        while idx < len(text):
            chunks.append((idx, text[idx : idx + chunk_size]))
            if idx + chunk_size >= len(text):
                break
            idx += chunk_size - overlap

        results: List[Dict[str, Any]] = []
        seen = set()
        try:
            with httpx.Client(timeout=20.0) as client:
                for batch_start in range(0, len(chunks), 5):
                    batch = chunks[batch_start : batch_start + 5]
                    docs = [{"id": str(i), "language": language, "text": txt} for i, (_, txt) in enumerate(batch)]
                    payload = {
                        "kind": "PiiEntityRecognition",
                        "parameters": {"modelVersion": "latest"},
                        "analysisInput": {"documents": docs},
                    }
                    resp = client.post(url, headers=headers, json=payload)
                    if resp.status_code != 200:
                        logger.warning(f"Azure Language PII returned HTTP {resp.status_code}")
                        continue
                    data = resp.json()
                    for doc_res in data.get("results", {}).get("documents", []):
                        doc_idx = int(doc_res.get("id", 0))
                        base_offset = batch[doc_idx][0]
                        for ent in doc_res.get("entities", []):
                            val = str(ent.get("text") or "").strip()
                            az_cat = str(ent.get("category") or "").strip()
                            az_sub = str(ent.get("subcategory") or "").strip()
                            conf = float(ent.get("confidenceScore") or 0.75)
                            g_start = base_offset + int(ent.get("offset") or 0)
                            g_end = g_start + int(ent.get("length") or len(val))
                            if not val:
                                continue
                            # Skip generic non-birth dates from Azure DateTime unless contextually DOB
                            if az_cat == "DateTime" and az_sub not in ("Date",):
                                continue
                            key = (az_cat, val.lower(), g_start // 20)
                            if key in seen:
                                continue
                            seen.add(key)
                            mapped_cat = _AZURE_PII_CATEGORY_MAP.get(az_cat, "Other personal information")
                            results.append(
                                {
                                    "label": az_sub or az_cat,
                                    "entity_type": (az_sub or az_cat).lower(),
                                    "value": val,
                                    "original_value": val,
                                    "personal_category": mapped_cat,
                                    "confidence": round(conf, 4),
                                    "detection_confidence": round(conf, 4),
                                    "detection_pass": "azure_language_pii",
                                    "start": g_start,
                                    "end": g_end,
                                    "source": "azure_language_pii",
                                }
                            )
        except Exception as exc:
            logger.warning(f"Azure Language PII failed cleanly: {exc}")
        return results


class AzureDocumentIntelligenceProvider:
    """Optional Azure AI Document Intelligence (prebuilt-layout) REST client."""

    @staticmethod
    def is_configured() -> bool:
        s = get_app_settings()
        return bool(s.AZURE_DOC_INTEL_ENABLED and (s.AZURE_DOC_INTEL_ENDPOINT or "").strip() and (s.AZURE_DOC_INTEL_KEY or "").strip())

    @staticmethod
    def analyze_file(file_path: str) -> Optional[Dict[str, Any]]:
        if not AzureDocumentIntelligenceProvider.is_configured() or not file_path or not os.path.exists(file_path):
            return None
        s = get_app_settings()
        endpoint = s.AZURE_DOC_INTEL_ENDPOINT.rstrip("/")
        url = f"{endpoint}/documentintelligence/documentModels/prebuilt-layout:analyze?api-version=2024-11-30"
        headers = {
            "Ocp-Apim-Subscription-Key": s.AZURE_DOC_INTEL_KEY.strip(),
            "Content-Type": "application/octet-stream",
        }
        try:
            with open(file_path, "rb") as fh:
                raw_bytes = fh.read()
            with httpx.Client(timeout=30.0) as client:
                resp = client.post(url, headers=headers, content=raw_bytes)
                if resp.status_code not in (200, 202):
                    logger.warning(f"Azure Document Intelligence returned HTTP {resp.status_code}")
                    return None
                op_url = resp.headers.get("Operation-Location") or resp.headers.get("operation-location")
                result_data: Optional[Dict[str, Any]] = None
                if resp.status_code == 200:
                    result_data = resp.json()
                elif op_url:
                    for _ in range(25):
                        time.sleep(1.0)
                        poll = client.get(op_url, headers={"Ocp-Apim-Subscription-Key": s.AZURE_DOC_INTEL_KEY.strip()})
                        if poll.status_code == 200:
                            pdata = poll.json()
                            status = str(pdata.get("status") or "").lower()
                            if status == "succeeded":
                                result_data = pdata
                                break
                            if status == "failed":
                                return None
                if not result_data:
                    return None
                ar = result_data.get("analyzeResult", {})
                pages_text: Dict[int, str] = {}
                for pg in ar.get("pages", []):
                    pnum = int(pg.get("pageNumber") or 1)
                    lines = [str(ln.get("content") or "") for ln in pg.get("lines", [])]
                    pages_text[pnum] = "\n".join(lines).strip()
                tables_out: List[Dict[str, Any]] = []
                for tbl in ar.get("tables", []):
                    rc = int(tbl.get("rowCount") or 0)
                    cc = int(tbl.get("columnCount") or 0)
                    grid = [[""] * cc for _ in range(rc)]
                    for cell in tbl.get("cells", []):
                        r_i = int(cell.get("rowIndex") or 0)
                        c_i = int(cell.get("columnIndex") or 0)
                        if 0 <= r_i < rc and 0 <= c_i < cc:
                            grid[r_i][c_i] = str(cell.get("content") or "").strip()
                    if grid:
                        tables_out.append({"headers": grid[0], "rows": grid[1:]})
                return {
                    "full_text": str(ar.get("content") or ""),
                    "pages_text": pages_text,
                    "tables": tables_out,
                    "source": "azure_doc_intelligence",
                }
        except Exception as exc:
            logger.warning(f"Azure Document Intelligence failed cleanly: {exc}")
            return None


def gemini_enrich_pii_and_relationships(text: str) -> List[Dict[str, Any]]:
    """Optional structured-JSON Gemini PII & relationship enhancer (verbatim-validated)."""
    from app.core.privacy import is_external_ai_allowed

    if not is_external_ai_allowed() or not (text or "").strip():
        return []
    api_key = (os.getenv("GEMINI_API_KEY") or "").strip()
    if not api_key:
        return []

    model = (os.getenv("GEMINI_MODEL") or "gemini-2.5-flash").strip()
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    prompt = (
        "Extract ONLY genuine Personal Identifiable Information (PII) present verbatim in the document below. "
        "Return strict JSON: {\"entities\": [{\"label\": str, \"value\": str, \"category\": "
        "\"Identity|IDs|Contact|Address|Financial|Employment|Education|Relationships|Medical|Digital identifiers|Biometric\", "
        "\"associated_person\": str_or_null, \"confidence\": float}]}. "
        "Rules: 1) Every 'value' MUST appear verbatim in the text. 2) Classify UPI handles as Financial, never Contact. "
        "3) Classify ID/document/contractor/customer references as IDs, never Relationships. "
        "4) Exclude general business totals, invoice dates, switchboard/clinic/emergency-service numbers, and unconfirmed margin notes.\n\n"
        f"DOCUMENT:\n{text[:12000]}"
    )
    try:
        with httpx.Client(timeout=20.0) as client:
            resp = client.post(
                url,
                json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"responseMimeType": "application/json", "temperature": 0.1},
                },
            )
            if resp.status_code != 200:
                return []
            raw = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
            parsed = json.loads(raw)
            out: List[Dict[str, Any]] = []
            low_text = text.lower()
            for ent in parsed.get("entities", []) or []:
                val = str(ent.get("value") or "").strip()
                lbl = str(ent.get("label") or "").strip()
                if not val or val.lower() not in low_text:
                    continue
                pos = low_text.find(val.lower())
                conf = float(ent.get("confidence") or 0.85)
                out.append(
                    {
                        "label": lbl or "Personal Detail",
                        "original_label": lbl or None,
                        "entity_type": lbl.lower() or "personal detail",
                        "value": val,
                        "original_value": val,
                        "personal_category": str(ent.get("category") or "Identity"),
                        "associated_person": ent.get("associated_person") or None,
                        "person_group": ent.get("associated_person") or "Unassigned PII",
                        "confidence": round(conf, 4),
                        "detection_confidence": round(conf, 4),
                        "classification_confidence": round(conf, 4),
                        "detection_pass": "gemini_structured_pii",
                        "start": max(0, pos),
                        "end": max(0, pos) + len(val),
                        "source": "gemini_pii",
                    }
                )
            return out
    except Exception as exc:
        logger.debug(f"Gemini structured PII enrichment skipped: {exc}")
        return []
