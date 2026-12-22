"""Person/role grouping, deduplication, and conflict-aware cross-document association."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Set, Tuple

_ROLE_KEYWORDS = {
    "recipient": ("recipient", "bill to", "ship to", "consignee", "deliver to"),
    "signatory": ("signatory", "signed by", "authorized", "witness"),
    "patient": ("patient", "member", "insured"),
    "emergency_contact": ("emergency", "guardian", "spouse", "next of kin", "father", "mother", "beneficiary"),
    "owner": ("applicant", "account holder", "cardholder", "customer", "employee", "owner", "holder", "name"),
}


def infer_entity_role(label: str, context_text: str = "") -> str:
    combined = f"{label} {context_text}".lower()
    for role, kws in _ROLE_KEYWORDS.items():
        if any(kw in combined for kw in kws):
            return role
    return "owner"


def _entity_norm_value(item: Dict[str, Any]) -> str:
    val = re.sub(r"\s+", " ", str(item.get("value") or "").strip())
    digits = re.sub(r"\D", "", val)
    lbl = str(item.get("label") or "").lower()
    if len(digits) >= 10 and ("+" in val or "-" in val or " " in val or "phone" in lbl or "mobile" in lbl):
        return f"phone:{digits[-10:]}"
    return val.lower()


def deduplicate_entities(entities: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Deduplicate redundant detections while preserving distinct roles and explicit field labels."""
    by_key: Dict[str, Dict[str, Any]] = {}
    labeled_vals_by_role: Dict[Tuple[str, str], str] = {}

    # First pass: index explicit document/labeled occurrences per (role, norm_val)
    for item in entities:
        val = re.sub(r"\s+", " ", str(item.get("value") or "").strip())
        if not val:
            continue
        nv = _entity_norm_value(item)
        role = item.get("role") or infer_entity_role(str(item.get("label") or ""), str(item.get("source_text") or ""))
        is_doc_origin = item.get("source") not in ("gliner", "pattern_unlabeled", "contextual_cue") or bool(item.get("original_label"))
        if is_doc_origin:
            lbl_norm = re.sub(r"\s+", " ", str(item.get("original_label") or item.get("label") or "").strip().lower())
            labeled_vals_by_role.setdefault((role, nv), lbl_norm)

    for item in entities:
        val = re.sub(r"\s+", " ", str(item.get("value") or "").strip())
        if not val:
            continue
        nv = _entity_norm_value(item)
        role = item.get("role") or infer_entity_role(str(item.get("label") or ""), str(item.get("source_text") or ""))
        is_doc_origin = item.get("source") not in ("gliner", "pattern_unlabeled", "contextual_cue") or bool(item.get("original_label"))
        lbl_norm = re.sub(r"\s+", " ", str(item.get("original_label") or item.get("label") or "").strip().lower())

        # If an unlabeled GLiNER/regex item duplicates an explicit labeled field in the same role, merge into it;
        # otherwise key by (role, explicit_label_or_empty, nv) so distinct field labels (e.g. Present vs Permanent Address) survive.
        if not is_doc_origin and (role, nv) in labeled_vals_by_role:
            norm_key = f"{role}|{labeled_vals_by_role[(role, nv)]}|{nv}"
        elif is_doc_origin:
            norm_key = f"{role}|{lbl_norm}|{nv}"
        else:
            norm_key = f"{role}||{nv}"

        existing = by_key.get(norm_key)
        if not existing:
            copy_item = dict(item)
            copy_item["role"] = role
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
                by_key[norm_key]["role"] = role
                by_key[norm_key]["pages"] = merged_pages
    return list(by_key.values())


def group_entities_by_person_and_role(entities: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Associate entities with their corresponding individuals without inventing links.

    Unassignable entities in multi-person or ambiguous documents are placed in 'Unassigned PII'.
    """
    deduped = deduplicate_entities(entities)
    person_anchors: List[Tuple[int, int, str, str]] = []  # (page, start_or_idx, role, name)
    for idx, ent in enumerate(deduped):
        lbl = str(ent.get("label") or "").lower()
        cat = str(ent.get("personal_category") or ent.get("category") or "")
        etype = str(ent.get("entity_type") or "").lower()
        role = ent.get("role") or infer_entity_role(lbl, str(ent.get("source_text") or ""))
        ent["role"] = role
        is_person_name = (
            cat == "Identity"
            and not any(k in lbl for k in ("code", "id", "number", "birth", "dob", "gender", "nationality", "occupation"))
            and (
                any(k in lbl for k in ("name", "person", "applicant", "patient", "holder", "recipient", "employee", "guardian", "spouse", "signatory"))
                or any(k in etype for k in ("person name", "full name", "emergency contact", "spouse", "guardian", "signature"))
            )
        )
        if is_person_name:
            pos = int(ent.get("start") or idx * 100)
            pg = int(ent.get("page") or 1)
            person_anchors.append((pg, pos, role, str(ent.get("value") or "").strip()))

    owner_anchors = [a for a in person_anchors if a[2] == "owner"]
    groups: Dict[str, Dict[str, Any]] = {}
    for idx, ent in enumerate(deduped):
        role = ent.get("role") or "owner"
        pg = int(ent.get("page") or 1)
        pos = int(ent.get("start") or idx * 100)

        # Match same-role anchor on same page (preceding) or single-anchor role
        same_role_anchors = [a for a in person_anchors if a[2] == role]
        same_page_preceding = [a for a in same_role_anchors if a[0] == pg and a[1] <= pos]

        matched_name: Optional[str] = None
        if same_page_preceding:
            matched_name = same_page_preceding[-1][3]
        elif len(same_role_anchors) == 1:
            matched_name = same_role_anchors[0][3]
        elif role == "owner" and len(owner_anchors) == 1 and len(person_anchors) <= 2:
            matched_name = owner_anchors[0][3]

        if matched_name:
            ent["associated_person"] = matched_name
            ent["person_group"] = matched_name
            g_key = f"{role}:{matched_name.lower()}"
            grp_role = role
            grp_person = matched_name
        else:
            ent["associated_person"] = None
            ent["person_group"] = "Unassigned PII"
            g_key = "unassigned:unassigned pii"
            grp_role = "unassigned"
            grp_person = "Unassigned PII"

        if g_key not in groups:
            groups[g_key] = {"role": grp_role, "person": grp_person, "entities": []}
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
