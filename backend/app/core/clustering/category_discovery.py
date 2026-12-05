"""Dynamic content-based document clustering, auto-naming, and user category management."""

from __future__ import annotations

import json
import logging
import os
import re
import uuid
from collections import Counter
from typing import Any, Dict, List, Optional

import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer

from app.core.clustering.embedding_provider import BGEEmbeddingProvider

logger = logging.getLogger("core.clustering.discovery")

CATEGORIES_STORE_DIR = os.path.abspath("data/categories")


def _store_path(batch_id: str) -> str:
    safe = re.sub(r"[^a-zA-Z0-9_\-]", "_", batch_id)
    return os.path.join(CATEGORIES_STORE_DIR, f"{safe}.json")


def load_batch_categories(batch_id: str) -> Optional[Dict[str, Any]]:
    path = _store_path(batch_id)
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as exc:
        logger.warning(f"Could not load categories cache for {batch_id}: {exc}")
        return None


def save_batch_categories(batch_id: str, payload: Dict[str, Any]) -> None:
    os.makedirs(CATEGORIES_STORE_DIR, exist_ok=True)
    path = _store_path(batch_id)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    os.replace(tmp, path)


def build_document_representation(doc: Dict[str, Any]) -> str:
    """Build semantic text representation from actual document content and extracted fields (not filename)."""
    parts: List[str] = []
    if doc.get("type") and str(doc.get("type")).lower() not in ("unknown", "general document"):
        parts.append(f"Type hint: {doc['type']}")
    if doc.get("document_summary"):
        parts.append(str(doc["document_summary"]))
    fields = doc.get("fields") or []
    field_strs = [f"{f.get('label', '')}: {f.get('value', '')}" for f in fields[:20] if f.get("value")]
    if field_strs:
        parts.append("Fields: " + "; ".join(field_strs))
    raw_by_page = doc.get("raw_text_by_page") or {}
    if isinstance(raw_by_page, dict):
        text_snippet = " ".join(str(v) for _, v in sorted(raw_by_page.items())[:3])
    else:
        text_snippet = str(raw_by_page)
    if text_snippet.strip():
        parts.append(text_snippet.strip()[:1500])
    return "\n".join(parts).strip()


def _auto_name_and_describe_cluster(cluster_docs: List[Dict[str, Any]], cluster_texts: List[str]) -> Dict[str, str]:
    """Generate a meaningful category name and description from cluster content & structure."""
    # Check if docs share a clear non-generic classifier label
    known_types = [
        str(d.get("type") or "").strip()
        for d in cluster_docs
        if d.get("type") and str(d.get("type")).strip().lower() not in ("unknown", "general document", "could not read", "not sure of the type")
        and float(d.get("type_confidence") or 0.0) >= 0.72
    ]
    if known_types:
        top_type, cnt = Counter(known_types).most_common(1)[0]
        if cnt >= max(1, len(cluster_docs) // 2):
            return {
                "name": top_type,
                "description": f"Documents grouped semantically as {top_type} ({len(cluster_docs)} file{'s' if len(cluster_docs) != 1 else ''}).",
            }

    # Unfamiliar / novel document type: extract top keyphrases via TF-IDF
    joined = " ".join(cluster_texts).strip()
    if not joined or len(joined) < 15:
        return {"name": "Uncertain / Needs Review", "description": "Insufficient readable text to classify reliably."}

    try:
        vec = TfidfVectorizer(stop_words="english", ngram_range=(1, 2), max_features=20)
        mat = vec.fit_transform(cluster_texts)
        scores = np.asarray(mat.sum(axis=0)).ravel()
        terms = vec.get_feature_names_out()
        top_idx = scores.argsort()[::-1][:4]
        keywords = [str(terms[i]).title() for i in top_idx if len(str(terms[i])) >= 3]
        if keywords:
            label = " / ".join(keywords[:2])
            return {
                "name": f"Discovered: {label}",
                "description": f"Automatically discovered document category featuring: {', '.join(keywords)}.",
            }
    except Exception:
        pass

    return {
        "name": "Discovered Category",
        "description": f"Semantically grouped documents ({len(cluster_docs)} files).",
    }


def discover_batch_categories(
    batch_id: str,
    documents: List[Dict[str, Any]],
    similarity_threshold: float = 0.72,
    force_recompute: bool = False,
) -> Dict[str, Any]:
    """Cluster batch documents by semantic content, supporting unfamiliar types & preserving user edits."""
    if not force_recompute:
        existing = load_batch_categories(batch_id)
        if existing and len(existing.get("file_to_category", {})) == len(documents):
            return existing

    if not documents:
        res = {"batch_id": batch_id, "embedding_model": BGEEmbeddingProvider.DEFAULT_MODEL, "categories": [], "file_to_category": {}}
        save_batch_categories(batch_id, res)
        return res

    reps = [build_document_representation(d) for d in documents]
    emb_provider = BGEEmbeddingProvider.get_singleton()
    vectors = emb_provider.embed_texts(reps)

    # Greedy cosine centroid clustering (never forces unrelated singletons into wrong clusters)
    clusters: List[Dict[str, Any]] = []
    uncertain_docs: List[int] = []

    for idx, doc in enumerate(documents):
        rep = reps[idx]
        if len(rep) < 25 or str(doc.get("status") or "").lower() == "failed":
            uncertain_docs.append(idx)
            continue

        vec = vectors[idx]
        best_c = None
        best_sim = -1.0
        for c in clusters:
            sim = float(np.dot(vec, c["centroid"]))
            if sim > best_sim:
                best_sim = sim
                best_c = c

        if best_c is not None and best_sim >= similarity_threshold:
            best_c["doc_indices"].append(idx)
            # Recompute normalized centroid
            c_mat = vectors[best_c["doc_indices"]]
            mean_v = np.mean(c_mat, axis=0)
            norm = np.linalg.norm(mean_v)
            best_c["centroid"] = mean_v / (norm if norm > 0 else 1.0)
        else:
            clusters.append({"doc_indices": [idx], "centroid": vec})

    categories: List[Dict[str, Any]] = []
    file_to_category: Dict[str, str] = {}

    for c in clusters:
        c_docs = [documents[i] for i in c["doc_indices"]]
        c_texts = [reps[i] for i in c["doc_indices"]]
        # If a singleton has low type confidence and didn't match anything, mark it as uncertain instead of forcing
        if len(c_docs) == 1 and float(c_docs[0].get("type_confidence") or 0.0) < 0.55 and len(c_texts[0]) < 80:
            uncertain_docs.append(c["doc_indices"][0])
            continue

        meta = _auto_name_and_describe_cluster(c_docs, c_texts)
        cat_id = f"cat_{uuid.uuid4().hex[:8]}"
        f_ids = [str(d["id"]) for d in c_docs]
        for fid in f_ids:
            file_to_category[fid] = cat_id
        categories.append(
            {
                "id": cat_id,
                "name": meta["name"],
                "description": meta["description"],
                "file_ids": f_ids,
                "is_uncertain": meta["name"].startswith("Uncertain"),
                "user_modified": False,
            }
        )

    if uncertain_docs:
        u_id = f"cat_uncertain_{uuid.uuid4().hex[:6]}"
        u_fids = [str(documents[i]["id"]) for i in uncertain_docs]
        for fid in u_fids:
            file_to_category[fid] = u_id
        categories.append(
            {
                "id": u_id,
                "name": "Uncertain / Needs Review",
                "description": "Ambiguous, short, or unrelated documents kept separate for user review.",
                "file_ids": u_fids,
                "is_uncertain": True,
                "user_modified": False,
            }
        )

    payload = {
        "batch_id": batch_id,
        "embedding_model": emb_provider.model_id if emb_provider.is_loaded() else "tfidf_fallback",
        "categories": categories,
        "file_to_category": file_to_category,
    }
    save_batch_categories(batch_id, payload)
    return payload


def rename_category(batch_id: str, category_id: str, new_name: str, new_description: Optional[str] = None) -> Dict[str, Any]:
    data = load_batch_categories(batch_id)
    if not data:
        raise ValueError("Categories not initialized for this batch")
    for cat in data["categories"]:
        if cat["id"] == category_id:
            cat["name"] = new_name.strip()
            if new_description is not None:
                cat["description"] = new_description.strip()
            cat["user_modified"] = True
            cat["is_uncertain"] = False
            save_batch_categories(batch_id, data)
            return data
    raise ValueError("Category not found")


def merge_categories(batch_id: str, source_category_id: str, target_category_id: str) -> Dict[str, Any]:
    if source_category_id == target_category_id:
        raise ValueError("Cannot merge a category with itself")
    data = load_batch_categories(batch_id)
    if not data:
        raise ValueError("Categories not initialized for this batch")
    src = next((c for c in data["categories"] if c["id"] == source_category_id), None)
    tgt = next((c for c in data["categories"] if c["id"] == target_category_id), None)
    if not src or not tgt:
        raise ValueError("Source or target category not found")

    for fid in src["file_ids"]:
        if fid not in tgt["file_ids"]:
            tgt["file_ids"].append(fid)
        data["file_to_category"][fid] = tgt["id"]
    tgt["user_modified"] = True
    data["categories"] = [c for c in data["categories"] if c["id"] != source_category_id]
    save_batch_categories(batch_id, data)
    return data


def split_category(batch_id: str, category_id: str, file_ids: List[str], new_name: str) -> Dict[str, Any]:
    data = load_batch_categories(batch_id)
    if not data:
        raise ValueError("Categories not initialized for this batch")
    src = next((c for c in data["categories"] if c["id"] == category_id), None)
    if not src:
        raise ValueError("Category not found")
    move_set = set(file_ids) & set(src["file_ids"])
    if not move_set or len(move_set) >= len(src["file_ids"]):
        raise ValueError("Select a strict subset of files to split into a new category")

    src["file_ids"] = [fid for fid in src["file_ids"] if fid not in move_set]
    src["user_modified"] = True
    new_cat_id = f"cat_{uuid.uuid4().hex[:8]}"
    for fid in move_set:
        data["file_to_category"][fid] = new_cat_id
    data["categories"].append(
        {
            "id": new_cat_id,
            "name": new_name.strip() or "Split Category",
            "description": f"User-split category from '{src['name']}'.",
            "file_ids": list(move_set),
            "is_uncertain": False,
            "user_modified": True,
        }
    )
    save_batch_categories(batch_id, data)
    return data
