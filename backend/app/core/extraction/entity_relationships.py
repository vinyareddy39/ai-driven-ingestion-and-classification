"""Person/role grouping, deduplication, and conflict-aware cross-document association."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Set, Tuple

_ROLE_KEYWORDS = {
    "recipient": ("recipient", "bill to", "ship to", "consignee", "deliver to"),
    "signatory": ("signatory", "signed by", "authorized", "witness"),
    "patient": ("patient", "member", "insured"),
    "emergency_contact": ("emergency", "guardian", "spouse", "next of kin", "father", "mother"),
    "owner": ("applicant", "account holder", "cardholder", "customer", "employee", "owner", "holder", "name"),
}


def infer_entity_role(label: str, context_text: str = "") -> str:
    combined = f"{label} {context_text}".lower()
    for role, kws in _ROLE_KEYWORDS.items():
        if any(kw in combined for kw in kws):
            return role
    return "owner"


def deduplicate_entities(entities: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    by_key: Dict[str, Dict[str, Any]] = {}
    for item in entities:
        val = re.sub(r"\s+", " ", str(item.get("value") or "").strip())
        if not val:
            continue
        digits = re.sub(r"\D", "", val)
        norm_key = f"phone:{digits[-10:]}" if (len(digits) >= 10 and ("+" in val or "-" in val or " " in val or "phone" in str(item.get("label") or "").lower() or "mobile" in str(item.get("label") or "").lower())) else val.lower()
        existing = by_key.get(norm_key)
        if not existing:
            copy_item = dict(item)
            copy_item["pages"] = sorted({int(item.get("page") or 1)})
            by_key[norm_key] = copy_item
        else:
            existing["pages"] = sorted(set(existing.get("pages", [1])) | {int(item.get("page") or 1)})
            ex_is_doc = existing.get("source") not in ("gliner", "pattern_unlabeled")
            new_is_doc = item.get("source") not in ("gliner", "pattern_unlabeled")
            prefer_new = (new_is_doc and not ex_is_doc) or (
                new_is_doc == ex_is_doc and float(item.get("confidence", 0.0) or 0.0) > float(existing.get("confidence", 0.0) or 0.0)
            )
            if prefer_new:
                merged_pages = existing["pages"]
                by_key[norm_key] = dict(item)
                by_key[norm_key]["pages"] = merged_pages
    return list(by_key.values())


def group_entities_by_person_and_role(entities: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    deduped = deduplicate_entities(entities)
    persons_by_role: Dict[str, str] = {}
    for ent in deduped:
        lbl = str(ent.get("label") or "").lower()
        cat = str(ent.get("personal_category") or ent.get("category") or "")
        role = ent.get("role") or infer_entity_role(lbl, str(ent.get("source_text") or ""))
        ent["role"] = role
        if cat == "Identity" and any(k in lbl for k in ("name", "person", "applicant", "patient", "holder", "recipient")):
            persons_by_role.setdefault(role, str(ent.get("value") or ""))

    groups: Dict[str, Dict[str, Any]] = {}
    for ent in deduped:
        role = ent.get("role") or "owner"
        person_name = persons_by_role.get(role) or persons_by_role.get("owner") or role.replace("_", " ").title()
        g_key = f"{role}:{person_name.lower()}"
        if g_key not in groups:
            groups[g_key] = {"role": role, "person": person_name, "entities": []}
        groups[g_key]["entities"].append(ent)
    return list(groups.values())


def _norm_email(val: str) -> str:
    return (val or "").strip().lower()


def _norm_phone(val: str) -> str:
    digits = re.sub(r"\D", "", val or "")
    return digits[-10:] if len(digits) >= 10 else ""


def _norm_id(val: str) -> str:
    return re.sub(r"[\s\-]+", "", (val or "").strip().upper())


def _extract_profile_signals(file_id: str, file_name: str, items: List[Dict[str, Any]]) -> Dict[str, Any]:
    names: Set[str] = set()
    emails: Set[str] = set()
    phones: Set[str] = set()
    ids: Set[str] = set()
    dobs: Set[str] = set()

    for it in items:
        lbl = str(it.get("label") or "").lower()
        cat = str(it.get("personal_category") or it.get("category") or "")
        val = str(it.get("value") or "").strip()
        if not val:
            continue
        if cat == "Identity" and any(k in lbl for k in ("name", "person", "applicant", "holder", "patient")):
            names.add(re.sub(r"\s+", " ", val.lower()))
        elif "email" in lbl or "@" in val:
            emails.add(_norm_email(val))
        elif cat == "Contact" or any(k in lbl for k in ("phone", "mobile", "tel")):
            p = _norm_phone(val)
            if p:
                phones.add(p)
        elif cat == "IDs" or any(k in lbl for k in ("aadhaar", "pan", "passport", "ssn", "license", "employee id", "student id")):
            nid = _norm_id(val)
            if len(nid) >= 5:
                ids.add(nid)
        elif "birth" in lbl or "dob" in lbl:
            dobs.add(re.sub(r"\s+", "", val.lower()))

    return {
        "file_id": file_id,
        "file_name": file_name,
        "names": names,
        "emails": emails,
        "phones": phones,
        "ids": ids,
        "dobs": dobs,
        "items": items,
    }


def _signals_conflict(a: Dict[str, Any], b: Dict[str, Any]) -> Tuple[bool, str]:
    """Never merge two people if their strong distinguishing attributes conflict."""
    if a["dobs"] and b["dobs"] and not (a["dobs"] & b["dobs"]):
        return True, "Different dates of birth"
    if a["ids"] and b["ids"] and not (a["ids"] & b["ids"]):
        return True, "Different government/identity numbers"
    if a["emails"] and b["emails"] and not (a["emails"] & b["emails"]):
        return True, "Different email addresses"
    if a["phones"] and b["phones"] and not (a["phones"] & b["phones"]):
        return True, "Different phone numbers"
    return False, ""


def associate_entities_across_batch(file_entries: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Associate personal details across documents into individual profiles without false-merging namesakes."""
    profiles: List[Dict[str, Any]] = []

    for entry in file_entries:
        sig = _extract_profile_signals(
            file_id=str(entry.get("file_id") or ""),
            file_name=str(entry.get("file_name") or ""),
            items=list(entry.get("items") or []),
        )
        if not sig["items"]:
            continue

        matched_profile = None
        needs_review = False
        review_reason = ""

        for prof in profiles:
            conflict, conflict_reason = _signals_conflict(prof, sig)
            if conflict:
                if prof["names"] & sig["names"]:
                    needs_review = True
                    review_reason = f"Same/similar name but {conflict_reason.lower()} — kept separate."
                continue

            strong_match = bool(
                (prof["emails"] & sig["emails"])
                or (prof["phones"] & sig["phones"])
                or (prof["ids"] & sig["ids"])
                or ((prof["names"] & sig["names"]) and (prof["dobs"] & sig["dobs"]))
            )
            if strong_match:
                matched_profile = prof
                break

            if prof["names"] & sig["names"]:
                # Name-only match without strong ID/contact/DOB confirmation -> keep separate & flag for review
                needs_review = True
                review_reason = "Name-only match across documents without confirming ID, email, phone, or DOB."

        if matched_profile is not None:
            matched_profile["names"] |= sig["names"]
            matched_profile["emails"] |= sig["emails"]
            matched_profile["phones"] |= sig["phones"]
            matched_profile["ids"] |= sig["ids"]
            matched_profile["dobs"] |= sig["dobs"]
            matched_profile["documents"].append({"file_id": sig["file_id"], "file_name": sig["file_name"]})
            for it in sig["items"]:
                it_copy = dict(it)
                it_copy["source_file_id"] = sig["file_id"]
                it_copy["source_file_name"] = sig["file_name"]
                matched_profile["items"].append(it_copy)
        else:
            display_name = (
                next((it.get("value") for it in sig["items"] if str(it.get("personal_category") or it.get("category")) == "Identity" and "name" in str(it.get("label") or "").lower()), None)
                or (sorted(sig["names"])[0].title() if sig["names"] else f"Individual ({sig['file_name']})")
            )
            tagged_items = []
            for it in sig["items"]:
                it_copy = dict(it)
                it_copy["source_file_id"] = sig["file_id"]
                it_copy["source_file_name"] = sig["file_name"]
                tagged_items.append(it_copy)

            profiles.append(
                {
                    "profile_id": f"person_{len(profiles) + 1}",
                    "display_name": display_name,
                    "names": set(sig["names"]),
                    "emails": set(sig["emails"]),
                    "phones": set(sig["phones"]),
                    "ids": set(sig["ids"]),
                    "dobs": set(sig["dobs"]),
                    "documents": [{"file_id": sig["file_id"], "file_name": sig["file_name"]}],
                    "items": tagged_items,
                    "needs_review": needs_review,
                    "review_reason": review_reason,
                }
            )

    clean_profiles: List[Dict[str, Any]] = []
    for p in profiles:
        deduped = deduplicate_entities(p["items"])
        clean_profiles.append(
            {
                "profile_id": p["profile_id"],
                "display_name": p["display_name"],
                "documents": p["documents"],
                "items": deduped,
                "item_count": len(deduped),
                "needs_review": p["needs_review"],
                "review_reason": p["review_reason"],
            }
        )
    return clean_profiles
