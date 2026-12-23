"""English-only Hugging Face embedding provider (BAAI/bge-small-en-v1.5) with TF-IDF fallback."""

from __future__ import annotations

from collections import OrderedDict
import hashlib
import logging
from typing import Any, List, Optional

import numpy as np

from app.core.ocr.huggingface_provider import (
    HuggingFaceProviderBase,
    has_sufficient_disk_space,
    is_hf_offline,
)
from app.core.settings import get_app_settings

logger = logging.getLogger("core.clustering.embeddings")


class BGEEmbeddingProvider(HuggingFaceProviderBase):
    """Compact 33M-param English sentence embedding model for semantic document clustering."""

    DEFAULT_MODEL = "BAAI/bge-small-en-v1.5"

    def __init__(self, model_id: Optional[str] = None, **kwargs: Any):
        resolved = model_id or get_app_settings().HF_EMBEDDING_MODEL or self.DEFAULT_MODEL
        super().__init__(model_id=resolved, **kwargs)
        self._vec_cache: "OrderedDict[str, np.ndarray]" = OrderedDict()

    def _ensure_loaded(self) -> bool:
        if self._model is not None and self._processor is not None:
            return True
        with self._load_lock:
            if self._model is not None and self._processor is not None:
                return True
            try:
                from transformers import AutoModel, AutoTokenizer

                logger.info(f"Loading embedding model={self.model_id} device={self.device} cache_dir={self.cache_dir}")
                loaded = False
                for cdir in (self.cache_dir, None):
                    try:
                        kw = self._from_pretrained_kwargs(local_only=True, cache_dir=cdir)
                        if cdir is None:
                            kw.pop("cache_dir", None)
                        self._processor = AutoTokenizer.from_pretrained(self.model_id, **kw)
                        self._model = AutoModel.from_pretrained(self.model_id, **kw)
                        loaded = True
                        break
                    except Exception:
                        continue

                if not loaded:
                    if is_hf_offline() or not has_sufficient_disk_space(self.cache_dir, min_gb=0.5):
                        raise RuntimeError(f"Embedding weights for {self.model_id} unavailable offline or low disk.")
                    kw_net = self._from_pretrained_kwargs(local_only=False)
                    self._processor = AutoTokenizer.from_pretrained(self.model_id, **kw_net)
                    self._model = AutoModel.from_pretrained(self.model_id, **kw_net)

                self._model.eval()
                if self.device == "cuda":
                    self._model.to("cuda")
                logger.info(f"Embedding model loaded successfully: model={self.model_id} device={self.device}")
                return True
            except Exception as exc:
                self._load_error = str(exc)
                logger.warning(f"Embedding model load failed ({self.model_id}): {exc}")
                return False

    def embed_texts(self, texts: List[str], batch_size: int = 32) -> np.ndarray:
        """Return L2-normalized float32 embeddings (N, D) using cached + batched HF model or TF-IDF fallback."""
        if not texts:
            return np.zeros((0, 384), dtype=np.float32)

        settings = get_app_settings()
        cleaned = [(t or "").strip()[:2000] or "empty document" for t in texts]
        hashes = [hashlib.sha256(c.encode("utf-8", errors="ignore")).hexdigest() for c in cleaned]

        fast_vision_mode = __import__("os").getenv("FAST_EXTERNAL_VISION", "false").lower() in ("true", "1")
        if settings.HF_EMBEDDING_ENABLED and (not fast_vision_mode or self.is_loaded()) and self._ensure_loaded():
            import torch

            out_vecs: List[Optional[np.ndarray]] = [None] * len(cleaned)
            miss_indices: List[int] = []
            for idx, h in enumerate(hashes):
                cached = self._vec_cache.get(h)
                if cached is not None:
                    out_vecs[idx] = cached
                else:
                    miss_indices.append(idx)

            if miss_indices:
                miss_texts = [cleaned[i] for i in miss_indices]
                computed: List[np.ndarray] = []
                for i in range(0, len(miss_texts), batch_size):
                    batch = miss_texts[i : i + batch_size]
                    enc = self._processor(batch, padding=True, truncation=True, max_length=256, return_tensors="pt")
                    enc = {k: v.to(self.device) for k, v in enc.items()}
                    with torch.inference_mode():
                        out = self._model(**enc)
                        mask = enc["attention_mask"].unsqueeze(-1).expand(out.last_hidden_state.size()).float()
                        summed = torch.sum(out.last_hidden_state * mask, dim=1)
                        counts = torch.clamp(mask.sum(dim=1), min=1e-9)
                        emb = summed / counts
                        emb = torch.nn.functional.normalize(emb, p=2, dim=1)
                        computed.append(emb.detach().cpu().numpy().astype(np.float32))
                merged_misses = np.vstack(computed)
                for local_i, orig_i in enumerate(miss_indices):
                    vec = merged_misses[local_i]
                    out_vecs[orig_i] = vec
                    self._vec_cache[hashes[orig_i]] = vec
                    if len(self._vec_cache) > 1024:
                        self._vec_cache.popitem(last=False)

            return np.vstack([v for v in out_vecs if v is not None])

        # Deterministic offline fallback using scikit-learn TF-IDF (L2 normalized)
        from sklearn.feature_extraction.text import TfidfVectorizer

        vec = TfidfVectorizer(max_features=384, stop_words="english", ngram_range=(1, 2))
        mat = vec.fit_transform(cleaned).toarray().astype(np.float32)
        norms = np.linalg.norm(mat, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        return mat / norms
