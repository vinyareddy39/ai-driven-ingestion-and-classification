"""Memory monitoring and idle AI/OCR model resource release utilities."""

from __future__ import annotations

import gc
import logging
import os
from typing import Any, Dict, Optional, Set

import psutil

from app.core.settings import get_app_settings

logger = logging.getLogger("core.memory_monitor")


def get_memory_snapshot() -> Dict[str, Any]:
    """Return current process RSS and system RAM utilization."""
    vm = psutil.virtual_memory()
    proc = psutil.Process(os.getpid())
    rss_mb = round(proc.memory_info().rss / (1024 * 1024), 1)
    return {
        "process_rss_mb": rss_mb,
        "sys_ram_pct": round(float(vm.percent), 1),
        "sys_avail_gb": round(vm.available / (1024 ** 3), 2),
    }


def release_unused_models_if_needed(
    force: bool = False,
    keep: Optional[Set[str]] = None,
) -> Dict[str, Any]:
    """Unload idle OCR/AI singletons when system RAM exceeds MEMORY_PRESSURE_UNLOAD_PCT."""
    keep_set = {k.lower() for k in (keep or set())}
    settings = get_app_settings()
    threshold = float(getattr(settings, "MEMORY_PRESSURE_UNLOAD_PCT", 82.0) or 82.0)
    snap_before = get_memory_snapshot()

    if not force and snap_before["sys_ram_pct"] < threshold:
        return {"unloaded": [], "before": snap_before, "after": snap_before}

    unloaded = []
    if "paddle" not in keep_set:
        try:
            from app.core.ocr.paddle_provider import PaddleOCRProvider
            for lang, inst in list(PaddleOCRProvider._instances.items()):
                if inst.is_loaded():
                    inst.unload()
                    unloaded.append(f"paddle:{lang}")
        except Exception:
            pass

    if "trocr" not in keep_set:
        try:
            from app.core.ocr.trocr_provider import TrOCRProvider
            for key, inst in list(TrOCRProvider._instances.items()):
                if key.startswith("TrOCRProvider") and inst.is_loaded():
                    inst.unload()
                    unloaded.append(key)
        except Exception:
            pass

    if "gliner" not in keep_set:
        try:
            from app.core.extraction.gliner_provider import GLiNERProvider
            for key, inst in list(GLiNERProvider._instances.items()):
                if "GLiNERProvider" in key and inst.is_loaded():
                    inst.unload()
                    unloaded.append(key)
        except Exception:
            pass

    if "bge" not in keep_set:
        try:
            from app.core.clustering.embedding_provider import BGEEmbeddingProvider
            for key, inst in list(BGEEmbeddingProvider._instances.items()):
                if "BGEEmbeddingProvider" in key and inst.is_loaded():
                    inst.unload()
                    unloaded.append(key)
        except Exception:
            pass

    gc.collect()
    snap_after = get_memory_snapshot()
    if unloaded:
        logger.info(
            f"Memory monitor unloaded {unloaded}: rss {snap_before['process_rss_mb']}MB -> {snap_after['process_rss_mb']}MB "
            f"(sys_ram={snap_after['sys_ram_pct']}%)"
        )
    return {"unloaded": unloaded, "before": snap_before, "after": snap_after}
