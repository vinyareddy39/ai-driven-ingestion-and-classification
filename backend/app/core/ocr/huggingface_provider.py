"""Base utilities, cache resolution, and thread-safe singleton management for Hugging Face models."""

from __future__ import annotations

import logging
import os
import shutil
import threading
from typing import Any, Dict, Optional

from app.core.settings import get_app_settings

logger = logging.getLogger("core.hf")


def resolve_hf_device(requested: Optional[str] = None) -> str:
    """Resolve 'cuda' or 'cpu' from config and PyTorch availability."""
    pref = (requested or get_app_settings().HF_DEVICE or "auto").strip().lower()
    if pref == "cpu":
        return "cpu"
    try:
        import torch

        return "cuda" if torch.cuda.is_available() else "cpu"
    except Exception:
        return "cpu"


def model_in_cache(model_id: str, cache_dir: Optional[str] = None) -> bool:
    """Return True if a Hugging Face repo snapshot already exists in cache_dir or user hub cache."""
    repo_folder = f"models--{model_id.replace('/', '--')}"
    candidates = []
    if cache_dir:
        candidates.append(os.path.join(cache_dir, repo_folder))
    candidates.append(os.path.join(os.path.expanduser("~"), ".cache", "huggingface", "hub", repo_folder))
    return any(os.path.isdir(p) and bool(os.listdir(p)) for p in candidates)


def has_sufficient_disk_space(path: str, min_gb: float = 1.0) -> bool:
    try:
        target = path if os.path.exists(path) else os.path.dirname(os.path.abspath(path)) or "."
        usage = shutil.disk_usage(target)
        return (usage.free / (1024 ** 3)) >= min_gb
    except Exception:
        return True


def is_hf_offline() -> bool:
    return (
        os.getenv("HF_HUB_OFFLINE", "").strip().lower() in ("1", "true", "yes")
        or os.getenv("TRANSFORMERS_OFFLINE", "").strip().lower() in ("1", "true", "yes")
    )


class HuggingFaceProviderBase:
    """Lazy-loaded, thread-safe base class for reusable local Hugging Face models."""

    _instances: Dict[str, "HuggingFaceProviderBase"] = {}
    _registry_lock = threading.Lock()

    def __init__(self, model_id: str, cache_dir: Optional[str] = None, device: Optional[str] = None):
        settings = get_app_settings()
        self.model_id = model_id
        self.cache_dir = cache_dir or settings.HF_MODEL_CACHE
        os.makedirs(self.cache_dir, exist_ok=True)
        self.device = resolve_hf_device(device)
        self.hf_token = settings.HF_TOKEN or os.getenv("HF_TOKEN") or None
        self._model: Any = None
        self._processor: Any = None
        self._load_lock = threading.Lock()
        self._load_error: Optional[str] = None

    @classmethod
    def get_singleton(cls, key: Optional[str] = None, *args: Any, **kwargs: Any) -> "HuggingFaceProviderBase":
        default_model = kwargs.get("model_id") or getattr(cls, "DEFAULT_MODEL", getattr(cls, "PRINTED_MODEL", "default"))
        cache_key = key or f"{cls.__name__}:{default_model}"
        with cls._registry_lock:
            inst = cls._instances.get(cache_key)
            if inst is None:
                inst = cls(*args, **kwargs)
                cls._instances[cache_key] = inst
            return inst

    def is_loaded(self) -> bool:
        return self._model is not None

    def unload(self) -> None:
        with self._load_lock:
            self._model = None
            self._processor = None
            try:
                import torch

                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
            except Exception:
                pass

    def _from_pretrained_kwargs(self, local_only: bool = True, cache_dir: Optional[str] = None) -> Dict[str, Any]:
        kw: Dict[str, Any] = {"local_files_only": local_only}
        effective_cache = cache_dir if cache_dir is not None else self.cache_dir
        if effective_cache:
            kw["cache_dir"] = effective_cache
        if self.hf_token:
            kw["token"] = self.hf_token
        return kw
