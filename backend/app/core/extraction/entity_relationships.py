"""Person/role grouping, deduplication, and conflict-aware cross-document association."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Set, Tuple

_ROLE_KEYWORDS = {
    "recipient": ("recipient", "bill to", "ship to", "consignee", "deliver to", "person to meet", "host"),
    "signatory": ("signatory", "signed by", "authorized", "witness"),
    "patient": ("patient", "member", "insured"),
    "clinician": ("doctor", "physician", "clinician", "dr.", "therapist", "practitioner", "clinic"),
    "technician": ("technician", "engineer", "inspector", "agent", "representative", "manager", "supervisor"),
    "emergency_contact": ("emergency", "guardian", "spouse", "next of kin", "father", "mother", "beneficiary", "relationship to"),
    "owner": ("applicant", "account holder", "cardholder", "customer", "employee", "visitor", "owner", "holder", "name"),
}


def infer_entity_role(label: str, context_text: str = "") -> str:
    combined = f"{label} {context_text}".lower()
    for role, kws in _ROLE_KEYWORDS.items():
        if any(re.search(rf"\b{re.escape(kw)}\b", combined) for kw in kws):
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

    # First pass: index explicit document fields per (role, norm_val)
    for item in entities:
        val = re.sub(r"\s+", " ", str(item.get("value") or "").strip())
        if not val:
            continue
        nv = _entity_norm_value(item)
        role = item.get("role") or infer_entity_role(str(item.get("label") or ""), str(item.get("source_text") or ""))
        is_doc_origin = item.get("source") not in ("gliner", "pattern_unlabeled", "contextual_cue", "presidio", "azure_language_pii", "gemini_pii")
        if is_doc_origin:
            lbl_norm = re.sub(r"\s+", " ", str(item.get("original_label") or item.get("label") or "").strip().lower())
            labeled_vals_by_role.setdefault((role, nv), lbl_norm)

    for item in entities:
        val = re.sub(r"\s+", " ", str(item.get("value") or "").strip())
        if not val:
            continue
        nv = _entity_norm_value(item)
        role = item.get("role") or infer_entity_role(str(item.get("label") or ""), str(item.get("source_text") or ""))
        is_doc_origin = item.get("source") not in ("gliner", "pattern_unlabeled", "contextual_cue", "presidio", "azure_language_pii", "gemini_pii")
        lbl_norm = re.sub(r"\s+", " ", str(item.get("original_label") or item.get("label") or "").strip().lower())

        # Merge any GLiNER/regex/contextual detection into matching document field (or each other) for the same (role, nv);
        # distinct document-origin field labels (e.g. Present Address vs Permanent Address) remain distinct.
        if not is_doc_origin and (role, nv) in labeled_vals_by_role:
            norm_key = f"{role}|{labeled_vals_by_role[(role, nv)]}|{nv}"
        elif is_doc_origin:
            norm_key = f"{role}|{lbl_norm}|{nv}"
        else:
            norm_key = f"{role}||{nv}"

        existing = by_key.get(norm_key)
        eng_name = str(item.get("detection_engine") or item.get("source") or "document")
        if not existing:
            copy_item = dict(item)
            copy_item["role"] = role
            copy_item["pages"] = sorted({int(item.get("page") or 1)})
            copy_item["detection_engine"] = eng_name
            copy_item["detection_engines"] = [eng_name]
            by_key[norm_key] = copy_item
        else:
            existing["pages"] = sorted(set(existing.get("pages", [1])) | {int(item.get("page") or 1)})
            engines = list(existing.get("detection_engines") or [existing.get("detection_engine") or "document"])
            if eng_name not in engines:
                engines.append(eng_name)
            ex_is_doc = existing.get("source") not in ("gliner", "pattern_unlabeled", "contextual_cue", "presidio", "azure_language_pii", "gemini_pii")
            new_is_doc = item.get("source") not in ("gliner", "pattern_unlabeled", "contextual_cue", "presidio", "azure_language_pii", "gemini_pii")
            prefer_new = (new_is_doc and not ex_is_doc) or (
                new_is_doc == ex_is_doc and float(item.get("confidence", 0.0) or 0.0) > float(existing.get("confidence", 0.0) or 0.0)
            )
            if prefer_new:
                merged_pages = existing["pages"]
                by_key[norm_key] = dict(item)
                by_key[norm_key]["role"] = role
                by_key[norm_key]["pages"] = merged_pages
                by_key[norm_key]["detection_engine"] = eng_name
                by_key[norm_key]["detection_engines"] = engines
            else:
                existing["detection_engines"] = engines
    return list(by_key.values())


_NAME_ROLE_SUFFIX_RE = re.compile(
    r"^(?P<name>[A-Za-z][A-Za-z.\s']{1,60}?)\s*(?:\(|[-–—,])\s*(?P<role>manager|supervisor|director|lead|engineer|technician|doctor|physician|consultant|witness|signatory|representative|agent|spouse|father|mother|guardian|dependent|emergency\s*contact|hr|admin)\)?\s*$",
    re.IGNORECASE,
)


def _strip_role_from_name(val: str) -> str:
    m = _NAME_ROLE_SUFFIX_RE.match((val or "").strip())
    return m.group("name").strip(" ,-–—") if m else (val or "").strip()


def _block_index_for_offset(offset: int, full_text: str) -> int:
    """Return 0-based paragraph/section block index separated by blank lines."""
    if not full_text or offset <= 0:
        return 0
    return len(re.findall(r"\n\s*\n", full_text[:offset]))


def group_entities_by_person_and_role(entities: List[Dict[str, Any]], full_text: str = "") -> List[Dict[str, Any]]:
    """Separate person discovery from entity association using blocks, roles, and explicit cues.

    Never blindly assigns an entity to the nearest or first person; ambiguous entities go to 'Unassigned PII'.
    """
    deduped = deduplicate_entities(entities)
    # Map (role, norm_val) -> list of original entity dicts so associated_person/person_group are also reflected on caller's list
    orig_by_key: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    for orig in entities:
        ov = _entity_norm_value(orig)
        orole = orig.get("role") or infer_entity_role(str(orig.get("label") or ""), str(orig.get("source_text") or ""))
        orig_by_key.setdefault((orole, ov), []).append(orig)
    person_anchors: List[Tuple[int, int, int, str, str]] = []  # (page, block_idx, start_or_idx, role, name)
    for idx, ent in enumerate(deduped):
        lbl = str(ent.get("label") or "").lower()
        cat = str(ent.get("personal_category") or ent.get("category") or "")
        etype = str(ent.get("entity_type") or "").lower()
        role = ent.get("role") or infer_entity_role(lbl, str(ent.get("source_text") or ""))
        ent["role"] = role
        val_str = str(ent.get("value") or "").strip()
        pos = int(ent.get("start") or 0)
        if pos == 0 and full_text and val_str:
            m_pos = full_text.find(val_str)
            if m_pos >= 0:
                pos = m_pos
        is_handle_or_email_prefix = (
            "@" in val_str
            or "username" in lbl
            or "username" in etype
            or "email" in lbl
            or (bool(full_text) and pos >= 0 and pos + len(val_str) < len(full_text) and full_text[pos + len(val_str)] == "@")
            or ("." in val_str and " " not in val_str and val_str.islower())
        )
        is_person_name = (
            cat == "Identity"
            and not is_handle_or_email_prefix
            and not any(k in lbl for k in ("code", "id", "number", "birth", "dob", "gender", "nationality", "occupation", "designation", "role"))
            and (
                any(k in lbl for k in ("name", "person", "applicant", "patient", "holder", "recipient", "employee", "customer", "visitor", "guardian", "spouse", "signatory", "emergency contact", "doctor", "technician", "manager", "representative", "witness"))
                or any(k in etype for k in ("person name", "full name", "emergency contact", "spouse", "guardian", "signature"))
            )
        )
        if is_person_name:
            blk = _block_index_for_offset(pos, full_text) if full_text else 0
            pg = int(ent.get("page") or 1)
            clean_anchor = _strip_role_from_name(val_str)
            person_anchors.append((pg, blk, pos or idx * 100, role, clean_anchor))

    owner_anchors = [a for a in person_anchors if a[3] == "owner"]
    groups: Dict[str, Dict[str, Any]] = {}
    for idx, ent in enumerate(deduped):
        role = ent.get("role") or "owner"
        pg = int(ent.get("page") or 1)
        pos = int(ent.get("start") or 0)
        if pos == 0 and full_text and ent.get("value"):
            m_pos = full_text.find(str(ent.get("value")))
            if m_pos >= 0:
                pos = m_pos
        blk = _block_index_for_offset(pos, full_text) if full_text else 0

        same_block_anchors = [a for a in person_anchors if a[0] == pg and a[1] == blk and a[2] <= (pos or idx * 100)]
        same_role_anchors = [a for a in person_anchors if a[3] == role]
        same_page_role = [a for a in same_role_anchors if a[0] == pg and a[2] <= (pos or idx * 100)]

        matched_name: Optional[str] = None
        if same_block_anchors:
            # Contiguous block anchor (e.g. Emergency contact: Mahesh Kulkarni -> Relationship / Phone on next lines)
            matched_name = same_block_anchors[-1][4]
        elif same_page_role:
            matched_name = same_page_role[-1][4]
        elif len(same_role_anchors) == 1:
            matched_name = same_role_anchors[0][4]
        elif role == "owner" and len(owner_anchors) == 1 and len(person_anchors) <= 2:
            matched_name = owner_anchors[0][4]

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

        for orig in orig_by_key.get((role, _entity_norm_value(ent)), []):
            orig["role"] = ent["role"]
            orig["associated_person"] = ent["associated_person"]
            orig["person_group"] = ent["person_group"]
        for orig in entities:
            if _entity_norm_value(orig) == _entity_norm_value(ent) and "associated_person" not in orig:
                orig["role"] = ent["role"]
                orig["associated_person"] = ent["associated_person"]
                orig["person_group"] = ent["person_group"]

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

    # Split multi-person files into per-person sub-entries when items carry distinct person_group names
    expanded_entries: List[Dict[str, Any]] = []
    for entry in file_entries:
        items = list(entry.get("items") or [])
        by_pg: Dict[str, List[Dict[str, Any]]] = {}
        for it in items:
            pg = str(it.get("person_group") or it.get("associated_person") or "").strip()
            if not pg or pg in ("Unassigned PII",):
                pg = "_default"
            by_pg.setdefault(pg, []).append(it)
        named_groups = [k for k in by_pg if k != "_default" and not re.match(r"^Person\s+\d+$", k, re.I)]
        if len(named_groups) > 1:
            for pg, sub_items in by_pg.items():
                expanded_entries.append({
                    "file_id": entry.get("file_id"),
                    "file_name": entry.get("file_name"),
                    "items": sub_items,
                })
        else:
            expanded_entries.append(entry)

    for entry in expanded_entries:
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
