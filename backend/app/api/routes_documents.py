"""Batch upload, progress tracking, dynamic results, field editing, learning corrections,

and ZIP download endpoints.

ZERO DEFAULTS:
- Columns are generated dynamically from the union of extracted labels in that group.
- Exact values preserved: no case conversion, comma preservation.
- Real duplicate tracking (SHA-256) with full re-reading and 'Same content as...' note.
- Real ZIP download containing original files, CSV, and multi-sheet Excel (.xlsx).
"""

import csv
import io
import json
import logging
import os
import re
import shutil
import threading
import time
import uuid
import zipfile
import asyncio
import hashlib
import hmac
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("routes_documents")

import openpyxl
from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, Header, HTTPException, Query, Request, Response, UploadFile, status
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel
from sqlalchemy import or_
from sqlalchemy.orm import Session
from app.core.settings import get_app_settings

from app.core.jwt_auth import get_current_user, get_optional_user
from app.models.db import (
    BatchHistoryModel,
    BatchModel,
    SendAuditModel,
    SystemSettingModel,
    EmailVerificationModel,
    EmailWebhookEventModel,
    RecipientConfirmCodeModel,
    CorrectionModel,
    FieldModel,
    FileModel,
    PersonalCorrectionLogModel,
    PersonalOverrideModel,
    UserModel,
    get_db,
    init_db,
)
from app.workers.vision_pipeline import (
    extract_document_vision,
    extract_embedded_text,
    extract_document_text_llm,
    cross_check_confidence,
    deskew_and_clean,
    detect_page_condition,
    render_first_page_image,
    render_page_to_png_bytes,
)
from app.core.providers import (
    PROMPT_VERSION,
    get_fallback_orchestrator,
)
from app.core.sensitivity import evaluate_document_sensitivity
from app.core.preprocessing import load_document_pages, preprocess_image
from app.core.generalized_pipeline import GeneralizedDocumentPipeline
from app.core.learned_registry import LearnedRegistry
from app.core.comprehensive_extractor import (
    UniversalDocumentReader,
    PasswordProtectedException,
    EmptyFileException,
    DamagedFileException,
    ExtractedDetail,
    ExtractionResult,
)

from app.core.file_type_support import (
    SUPPORTED_EXTENSIONS,
    FORBIDDEN_EXTENSIONS,
    MAX_FILE_BYTES,
    MAX_FILES_PER_BATCH,
    MAX_PAGES_PER_FILE,
    MAX_FILE_SECONDS,
    detect_real_format,
    extract_text_and_tables_for_format,
    unpack_zip_safely,
)
from app.adapters.virus import get_virus_scanner

UPLOAD_CHUNK_SIZE = 4 * 1024 * 1024  # 4 MB streaming chunks


def _get_max_batch_bytes() -> int:
    mb = int(os.getenv("MAX_BATCH_MB", "500") or "500")
    return max(1, mb) * 1024 * 1024


def _get_batch_existing_bytes(db: Session, batch_id: str) -> int:
    existing_files = db.query(FileModel).filter(FileModel.batch_id == batch_id).all()
    total = 0
    for ef in existing_files:
        if ef.stored_path and os.path.exists(ef.stored_path):
            try:
                total += os.path.getsize(ef.stored_path)
            except OSError:
                pass
    return total


def _stream_save_upload(upload: UploadFile, dest_path: str, max_allowed_bytes: int) -> tuple[int, str]:
    """Stream an UploadFile to disk in chunks, computing SHA-256 without loading 500MB into RAM."""
    import hashlib

    hasher = hashlib.sha256()
    written = 0
    try:
        upload.file.seek(0)
    except Exception:
        pass
    try:
        with open(dest_path, "wb") as f_out:
            while True:
                chunk = upload.file.read(UPLOAD_CHUNK_SIZE)
                if not chunk:
                    break
                written += len(chunk)
                if written > max_allowed_bytes:
                    raise HTTPException(
                        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        detail=f"Combined batch size exceeds the {max(1, _get_max_batch_bytes() // (1024 * 1024))} MB limit.",
                    )
                hasher.update(chunk)
                f_out.write(chunk)
    except Exception:
        if os.path.exists(dest_path):
            try:
                os.remove(dest_path)
            except OSError:
                pass
        raise
    return written, hasher.hexdigest()

_persistent_worker_loop: Optional[asyncio.AbstractEventLoop] = None
_persistent_worker_thread: Optional[threading.Thread] = None
_loop_init_lock = threading.Lock()


def get_persistent_worker_loop() -> asyncio.AbstractEventLoop:
    """Return a single persistent worker event loop for all background document processing."""
    global _persistent_worker_loop, _persistent_worker_thread
    if _persistent_worker_loop is None or not _persistent_worker_loop.is_running():
        with _loop_init_lock:
            if _persistent_worker_loop is None or not _persistent_worker_loop.is_running():
                _persistent_worker_loop = asyncio.new_event_loop()
                def _loop_runner():
                    asyncio.set_event_loop(_persistent_worker_loop)
                    _persistent_worker_loop.run_forever()
                _persistent_worker_thread = threading.Thread(
                    target=_loop_runner, daemon=True, name="PersistentWorkerLoop"
                )
                _persistent_worker_thread.start()
    return _persistent_worker_loop

router = APIRouter(prefix="/api", tags=["batches"])

STORAGE_DIR = os.path.abspath("data/storage")
DOWNLOADS_DIR = os.path.abspath("data/downloads")
os.makedirs(STORAGE_DIR, exist_ok=True)
os.makedirs(DOWNLOADS_DIR, exist_ok=True)


class FieldPayload(BaseModel):
    label: str
    value: str
    orig: Optional[str] = None
    orig_label: Optional[str] = None
    conf: Optional[float] = 1.0
    val_conf: Optional[float] = None
    lbl_conf: Optional[float] = None
    src: Optional[str] = "read"
    page: Optional[int] = 1
    bbox: Optional[Any] = None
    is_sensitive: Optional[bool] = False
    is_edited: Optional[bool] = False
    structure_type: Optional[str] = "label_value_pair"
    structure_group: Optional[str] = "fields"
    structure_confidence: Optional[float] = 1.0
    region_id: Optional[str] = None
    section: Optional[str] = "Overview"
    reading_order: Optional[int] = 1
    order: Optional[int] = 1
    reason: Optional[str] = ""
    suggested_label: Optional[str] = ""
    hint: Optional[str] = ""


class ReclassifyRegionRequest(BaseModel):
    new_structure_type: str


class UnlockFileRequest(BaseModel):
    password: str


class UpdateFieldsRequest(BaseModel):
    fields: List[FieldPayload]


def compute_sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def compute_cache_key(sha256: str, user_id: Optional[str] = None) -> str:
    """User-scoped cache key = sha256 + prompt_version + user_id."""
    raw = f"{sha256}:{PROMPT_VERSION}:{user_id or 'anon'}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


_sqlite_write_lock = threading.RLock()
_dispatch_lock = threading.Lock()
_dispatched_file_ids: set[str] = set()
_shared_worker_pool: Optional[Any] = None


def _resolve_local_processing_path(stored_path: str, filename: str) -> Tuple[str, bool]:
    """Return (local_path, is_temp_download). Downloads R2/S3 objects on demand for processing."""
    if stored_path and (stored_path.startswith("s3://") or stored_path.startswith("r2://")):
        import tempfile
        from app.adapters.storage import get_storage_adapter

        adapter = get_storage_adapter()
        # Strip scheme + bucket: s3://bucket/key -> key
        without_scheme = stored_path.split("://", 1)[1]
        key = without_scheme.split("/", 1)[1] if "/" in without_scheme else without_scheme
        ext = os.path.splitext(filename or key)[1] or ".bin"
        tmp_fd, tmp_path = tempfile.mkstemp(prefix="docproc_", suffix=ext)
        os.close(tmp_fd)
        adapter.download_to_path(key, tmp_path)
        return tmp_path, True
    return stored_path, False


def _dispatch_files_to_pool(file_ids: List[str]) -> None:
    """Dispatch newly uploaded files to either an external worker queue or the configured in-process pool."""
    global _shared_worker_pool
    import concurrent.futures

    if not file_ids:
        return

    settings = get_app_settings()
    if getattr(settings, "WORKER_MODE", "inprocess").strip().lower() == "external":
        from app.models.db import PipelineJobModel, get_db_session

        jdb = get_db_session()
        try:
            for fid in file_ids:
                job_id = f"batch_{fid}"
                existing = jdb.query(PipelineJobModel).filter(PipelineJobModel.job_id == job_id).first()
                if not existing:
                    jdb.add(
                        PipelineJobModel(
                            job_id=job_id,
                            queue_name="batch_files",
                            payload_json=json.dumps({"file_id": fid}),
                            status="QUEUED",
                        )
                    )
            safe_commit(jdb)
        finally:
            jdb.close()
        return

    from app.core.privacy import is_external_ai_allowed

    max_workers = max(1, int(getattr(settings, "BATCH_WORKERS", 4) or 4))
    try:
        import psutil
        if psutil.virtual_memory().available < int(1.8 * 1024 * 1024 * 1024):
            max_workers = min(max_workers, 2)
    except Exception:
        pass
    fast_vision_enabled = (
        os.getenv("FAST_EXTERNAL_VISION", "false").lower() in ("true", "1")
        and is_external_ai_allowed()
    )
    fast_ids: set = set()
    if fast_vision_enabled and len(file_ids) > 0:
        from app.models.db import get_db_session
        fdb = get_db_session()
        try:
            rows = fdb.query(FileModel.id, FileModel.original_name, FileModel.stored_path).filter(FileModel.id.in_(file_ids)).all()
            for row_id, orig_name, s_path in rows:
                if _detect_fast_vision_pages(s_path or "", orig_name or "") is not None:
                    fast_ids.add(row_id)
        except Exception:
            fast_ids = set()
        finally:
            fdb.close()

    with _dispatch_lock:
        if _shared_worker_pool is None:
            _shared_worker_pool = concurrent.futures.ThreadPoolExecutor(
                max_workers=max_workers, thread_name_prefix="idp_worker"
            )
        for fid in file_ids:
            if fid not in _dispatched_file_ids:
                _dispatched_file_ids.add(fid)
                if fid in fast_ids:
                    from app.core.async_provider_pool import submit_async_task
                    submit_async_task(_process_fast_vision_async(fid))
                else:
                    _shared_worker_pool.submit(process_file_background, fid)


def _is_blank_image_pil(im) -> bool:
    """Return True only when an image has no meaningful text or ink contrast."""
    from PIL import Image, ImageStat
    gray = im.convert("L").resize((512, 512), Image.Resampling.NEAREST)
    stat = ImageStat.Stat(gray)
    if float(stat.stddev[0]) >= 3.5:
        return False
    lo, hi = gray.getextrema()
    if (hi - lo) >= 40:
        hist = gray.histogram()
        dark_cutoff = max(1, hi - 35)
        if sum(hist[:dark_cutoff]) >= 25:
            return False
    return True


def _is_blank_document(stored_path: str) -> bool:
    """Fast (<15ms) blank-page check for images and single/multi-page PDFs."""
    if not stored_path or not os.path.exists(stored_path):
        return False
    ext = os.path.splitext(stored_path)[1].lower()
    try:
        if ext in (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"):
            from PIL import Image
            with Image.open(stored_path) as im:
                return _is_blank_image_pil(im)
        if ext == ".pdf":
            import fitz
            from PIL import Image
            import io
            with fitz.open(stored_path) as doc:
                if len(doc) == 0:
                    return True
                for i in range(min(len(doc), 2)):
                    if len((doc[i].get_text("text") or "").strip()) >= 10:
                        return False
                pix = doc[0].get_pixmap(dpi=72)
                with Image.open(io.BytesIO(pix.tobytes("png"))) as im:
                    if not _is_blank_image_pil(im):
                        return False
                return True
    except Exception:
        return False
    return False


_DIGITAL_ASYNC_EXTS = {
    ".txt", ".md", ".csv", ".tsv", ".json", ".html", ".xml", ".rtf",
    ".docx", ".doc", ".odt", ".xlsx", ".xls", ".ods", ".pptx", ".ppt", ".eml", ".msg",
}


def _detect_fast_vision_pages(stored_path: str, original_name: str) -> Optional[List[int]]:
    """Return target page numbers if file qualifies for concurrent asyncio fast path, else None."""
    fname_l = (original_name or "").lower()
    ext = os.path.splitext(fname_l)[1].lower()
    if ext in (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tiff", ".tif", ".heic"):
        return [1]
    if ext in _DIGITAL_ASYNC_EXTS:
        return [1]
    if ext == ".pdf" and stored_path and os.path.exists(stored_path):
        try:
            import fitz
            with fitz.open(stored_path) as fdoc:
                if not fdoc.needs_pass and len(fdoc) > 0:
                    return list(range(1, min(len(fdoc), 10) + 1))
        except Exception:
            pass
    return None


async def _process_fast_vision_async(file_id: str) -> None:
    """Process a FAST_EXTERNAL_VISION file concurrently in asyncio and perform 1 DB commit at the end."""
    import asyncio
    from sqlalchemy.orm import sessionmaker
    from app.core.async_provider_pool import extract_single_pass_async, extract_digital_text_async

    engine = init_db()
    SessionLocal = sessionmaker(bind=engine, autoflush=False)

    def _load_meta():
        db = SessionLocal()
        try:
            f = db.query(FileModel).filter(FileModel.id == file_id).first()
            if not f or (f.status in ["Done", "Done, check"] and f.finished_at is not None):
                return None
            batch = db.query(BatchModel).filter(BatchModel.id == f.batch_id).first()
            return {
                "id": f.id,
                "original_name": f.original_name,
                "stored_path": f.stored_path,
                "sha256": f.sha256,
                "created_at": f.created_at,
                "user_id": batch.user_id if batch else None,
            }
        finally:
            db.close()

    meta = await asyncio.to_thread(_load_meta)
    if not meta:
        return

    t0 = time.perf_counter()
    started_at = datetime.now(timezone.utc)
    queue_wait_ms = 0.0
    if meta["created_at"]:
        created = meta["created_at"] if meta["created_at"].tzinfo else meta["created_at"].replace(tzinfo=timezone.utc)
        queue_wait_ms = max(0.0, round((started_at - created).total_seconds() * 1000, 2))

    local_proc_path, is_temp_dl = await asyncio.to_thread(
        _resolve_local_processing_path, meta["stored_path"], meta["original_name"]
    )
    if await asyncio.to_thread(_is_blank_document, local_proc_path):
        def _save_blank():
            db = SessionLocal()
            try:
                f = db.query(FileModel).filter(FileModel.id == file_id).first()
                if not f:
                    return
                f.started_at = started_at
                f.finished_at = datetime.now(timezone.utc)
                f.doc_type = "Blank page"
                f.page_condition = "blank"
                f.stage = "Failed"
                f.status = "Failed"
                f.error = "Blank page — no readable text or content found."
                f.check_reasons = "Blank page"
                safe_commit(db)
            finally:
                db.close()

        await asyncio.to_thread(_save_blank)
        if is_temp_dl and local_proc_path and os.path.exists(local_proc_path):
            try:
                os.remove(local_proc_path)
            except OSError:
                pass
        return

    fast_pages = _detect_fast_vision_pages(local_proc_path, meta["original_name"]) or [1]
    real_ext, fmt_err = await asyncio.to_thread(detect_real_format, local_proc_path, meta["original_name"] or "")
    digital_raw_pages: Optional[Dict[int, str]] = None
    used_provider = "fast_external_vision_async"

    try:
        if fmt_err:
            vis_res = {"document_type": "Could not read", "fields": [], "tables": []}
        elif real_ext in _DIGITAL_ASYNC_EXTS:
            used_provider = "digital_async_fast"
            fmt_res = await asyncio.to_thread(extract_text_and_tables_for_format, local_proc_path, real_ext)
            if fmt_res.get("error"):
                vis_res = {"document_type": "Could not read", "fields": [], "tables": []}
            else:
                digital_raw_pages = fmt_res.get("pages_text") or {}
                vis_res = await extract_digital_text_async(digital_raw_pages, fmt_res.get("tables") or [])
        elif real_ext == ".pdf":
            def _extract_pdf_text_pages():
                import fitz
                out_p: Dict[int, str] = {}
                with fitz.open(local_proc_path) as pdoc:
                    for p in fast_pages:
                        if 1 <= p <= len(pdoc):
                            out_p[p] = (pdoc[p - 1].get_text("text") or "").strip()
                return out_p
            pdf_pages = await asyncio.to_thread(_extract_pdf_text_pages)
            if pdf_pages and all(len(t) >= 50 for t in pdf_pages.values()):
                used_provider = "digital_async_fast"
                digital_raw_pages = pdf_pages
                vis_res = await extract_digital_text_async(pdf_pages)
            else:
                vis_res = await extract_single_pass_async(local_proc_path, page_nums=fast_pages)
        else:
            vis_res = await extract_single_pass_async(local_proc_path, page_nums=fast_pages)
    except Exception as e:
        logger.warning(f"[{meta['original_name']}] async fast-path error ({e})")
        vis_res = {"fields": [], "tables": []}
    finally:
        if is_temp_dl and local_proc_path and os.path.exists(local_proc_path):
            try:
                os.remove(local_proc_path)
            except OSError:
                pass

    fields_list = vis_res.get("fields") or []
    tables_list = vis_res.get("tables") or []
    if not fields_list and not tables_list:
        # Mark rate-limited / unreadable cleanly without dumping into 200s CPU-hogging local Tesseract OCR
        def _save_vision_empty():
            db = SessionLocal()
            try:
                f = db.query(FileModel).filter(FileModel.id == file_id).first()
                if not f:
                    return
                f.started_at = started_at
                f.finished_at = datetime.now(timezone.utc)
                f.doc_type = vis_res.get("document_type") or "Could not read"
                f.stage = "Failed"
                f.status = "Failed"
                f.error = "No readable text found on this page."
                f.check_reasons = "No readable text found on this page"
                safe_commit(db)
            finally:
                db.close()

        await asyncio.to_thread(_save_vision_empty)
        return

    total_ms = round((time.perf_counter() - t0) * 1000, 2)
    doc_type = vis_res.get("document_type") or "Document"

    def _save_single_commit():
        db = SessionLocal()
        try:
            f = db.query(FileModel).filter(FileModel.id == file_id).first()
            if not f:
                return
            f.cache_key = compute_cache_key(f.sha256, user_id=meta["user_id"])
            f.started_at = started_at
            f.finished_at = datetime.now(timezone.utc)
            f.doc_type = doc_type
            f.page_count = len(fast_pages)
            f.provider_name = used_provider
            if digital_raw_pages:
                f.raw_text_by_page = json.dumps({str(k): v for k, v in digital_raw_pages.items()})
                f.page_count = len(digital_raw_pages)
            f.page_condition = "vision_fast_path"
            check_reasons_list = []
            try:
                from app.core.config_loader import ConfigLoader
                tax_keys = {str(k).lower() for k in (ConfigLoader.get_instance().taxonomy or {}).keys()}
                tax_titles = {str(v.get("title", "")).lower() for v in (ConfigLoader.get_instance().taxonomy or {}).values() if isinstance(v, dict)}
                known_types = tax_keys | tax_titles
            except Exception:
                known_types = set()

            if (doc_type or "").strip().lower() in ("", "document", "unknown", "general document"):
                check_reasons_list.append("Document type is uncertain")
            elif known_types and (doc_type or "").strip().lower() not in known_types:
                check_reasons_list.append(f"Document type '{doc_type}' is not in standard taxonomy")
            if vis_res.get("failed_pages"):
                check_reasons_list.append(f"Failed pages: {vis_res.get('failed_pages')}")

            low_conf_fields = [
                str(it.get("label") or "field")
                for it in fields_list
                if it.get("review") or float(it.get("confidence", 0.90) or 0.90) < 0.90
            ]
            if low_conf_fields:
                check_reasons_list.append(f"Low confidence or flagged fields: {', '.join(low_conf_fields[:4])}")
            if not fields_list:
                check_reasons_list.append("No fields extracted")

            f.stage = "Done"
            f.status = "Done, check" if check_reasons_list else "Done"
            f.error = None
            f.check_reasons = "; ".join(check_reasons_list) if check_reasons_list else None
            f.tables_data = json.dumps(tables_list) if tables_list else None

            new_fields = []
            pd_items = []
            sens_count = 0
            for idx, item in enumerate(fields_list):
                lbl = str(item.get("label") or "").replace("\x00", "").strip()
                val = str(item.get("value") or "").replace("\x00", "")
                conf = float(item.get("confidence", 0.90) or 0.90)
                is_sens = bool(item.get("is_sensitive", False))
                if is_sens:
                    sens_count += 1
                meta_obj = {
                    "is_personal": bool(item.get("is_personal", is_sens)),
                    "personal_category": item.get("personal_category") or "Identity",
                    "masked_value": item.get("masked_value") or val,
                    "person_group": item.get("person_group"),
                    "review": bool(item.get("review", False)),
                    "check_reason": item.get("check_reason"),
                }
                new_fields.append(
                    FieldModel(
                        id=str(uuid.uuid4()),
                        file_id=f.id,
                        label=lbl,
                        original_label=lbl,
                        value=val,
                        original_value=val,
                        confidence=conf,
                        source="vision_async",
                        position=idx + 1,
                        page=int(item.get("page", 1) or 1),
                        is_sensitive=is_sens,
                        meta_info=json.dumps(meta_obj),
                    )
                )
                if meta_obj["is_personal"]:
                    pd_items.append({
                        "label": lbl,
                        "type": lbl,
                        "value": val,
                        "masked_value": meta_obj["masked_value"],
                        "is_sensitive": is_sens,
                        "category": meta_obj["personal_category"],
                        "personal_category": meta_obj["personal_category"],
                        "person_group": meta_obj["person_group"],
                        "page": int(item.get("page", 1) or 1),
                        "confidence": conf,
                        "review": meta_obj["review"],
                        "check_reason": meta_obj["check_reason"],
                    })

            f.stage_timings = json.dumps({
                "queue_wait_ms": queue_wait_ms,
                "total_ms": total_ms,
                "provider": "fast_external_vision_async",
                "ocr_provider": "gemini_async_vision",
                "fallback_triggered": False,
                "details_count": len(new_fields),
                "sensitive_count": sens_count,
                "type_confidence": 0.85,
                "personal_details_cache_v3": pd_items,
                "stage_breakdown_ms": {"render_ocr_ms": total_ms, "extract_ms": 0.0, "verify_ms": 0.0, "total_ms": total_ms},
            })
            db.query(FieldModel).filter(FieldModel.file_id == f.id).delete()
            db.add_all(new_fields)
            safe_commit(db)
            logger.info(f"[{meta['original_name']}] ASYNC_VISION completed in {total_ms}ms ({len(new_fields)} fields)")
        finally:
            db.close()

    await asyncio.to_thread(_save_single_commit)


def safe_commit(db_session, max_retries=6):
    """Safely commit database transaction; use RLock only for SQLite busy locks."""
    is_sqlite = False
    try:
        is_sqlite = "sqlite" in str(db_session.bind.url).lower()
    except Exception:
        is_sqlite = False

    if is_sqlite:
        with _sqlite_write_lock:
            for attempt in range(max_retries):
                try:
                    db_session.commit()
                    return
                except Exception as e:
                    if "locked" in str(e).lower() and attempt < max_retries - 1:
                        time.sleep(0.10 * (2 ** attempt))
                        continue
                    raise
    else:
        db_session.commit()


def process_file_background(file_id: str, db_url: Optional[str] = None, force_fresh: bool = False):
    """Background worker processing a single document through Speed-First async pipeline."""
    import base64
    import cv2
    import fitz
    from sqlalchemy.orm import sessionmaker

    engine = init_db(db_url)
    SessionLocal = sessionmaker(bind=engine, autoflush=False)
    db = SessionLocal()
    db.autoflush = False

    t0 = time.perf_counter()
    hash_ms = 0.0
    text_check_ms = 0.0
    render_ms = 0.0
    deskew_ms = 0.0
    model_ms = 0.0
    db_write_ms = 0.0

    from app.core.privacy import set_user_external_ai, reset_user_external_ai

    _privacy_token = None
    f = None
    try:
        f = db.query(FileModel).filter(FileModel.id == file_id).first()
        if not f:
            return

        batch = db.query(BatchModel).filter(BatchModel.id == f.batch_id).first()
        user_id = batch.user_id if batch else None
        if user_id:
            from app.models.db import UserModel
            owner = db.query(UserModel).filter(UserModel.id == user_id).first()
            _privacy_token = set_user_external_ai(getattr(owner, "allow_external_ai", None) if owner else None)

        # 0. User-Scoped Cache Key: sha256 + prompt_version + user_id (scoped per user, never shared across users)
        t_h = time.perf_counter()
        cache_key = compute_cache_key(f.sha256, user_id=user_id)
        f.cache_key = cache_key
        hash_ms = round((time.perf_counter() - t_h) * 1000, 2)

        # Skip if already completed to prevent concurrent clobbering
        if f.status in ["Done", "Done, check"] and f.finished_at is not None:
            logger.info(f"File {f.original_name} already completed, skipping double execution.")
            return

        # Point 6: Every upload is read again from scratch. Nothing is skipped by cache or filename.
        # If identical content (SHA-256), mark "Same content as <earlier file>" note, but still read again.
        if user_id:
            earlier_dup = (
                db.query(FileModel)
                .join(BatchModel, BatchModel.id == FileModel.batch_id)
                .filter(
                    FileModel.sha256 == f.sha256,
                    BatchModel.user_id == user_id,
                    FileModel.id != f.id,
                    FileModel.created_at < f.created_at,
                )
                .order_by(FileModel.created_at.asc())
                .first()
            )
            if earlier_dup:
                f.duplicate_of = earlier_dup.original_name
                logger.info(f"Identical content detected for {f.original_name} (same content as {earlier_dup.original_name}). Reading again from scratch.")

        queue_wait_ms = 0.0
        if f.created_at:
            now_utc = datetime.now(timezone.utc)
            created = f.created_at if f.created_at.tzinfo else f.created_at.replace(tzinfo=timezone.utc)
            queue_wait_ms = max(0.0, round((now_utc - created).total_seconds() * 1000, 2))

        with _sqlite_write_lock:
            f.started_at = datetime.now(timezone.utc)
            f.stage = "Still reading"
            f.status = "Still reading"
            safe_commit(db)

        # 1. Multi-Format Universal Document Reading & Generalized Pipeline Processing
        t_read = time.perf_counter()
        MAX_RETRIES = 1 if os.getenv("FAST_EXTERNAL_VISION", "false").lower() in ("true", "1") else 3
        pipe_res = None
        error_category = None
        last_error = None

        local_proc_path, is_temp_dl = _resolve_local_processing_path(f.stored_path, f.original_name)
        timeout_sec = max(30, int(getattr(get_app_settings(), "OCR_TASK_TIMEOUT_SEC", 120) or 120))
        _fname_l = f.original_name.lower()
        if _fname_l.endswith(".heic"):
            try:
                import pillow_heif
                pillow_heif.register_heif_opener()
            except Exception:
                pass

        _real_ext, _fmt_err = detect_real_format(local_proc_path, f.original_name or "")
        if _fmt_err:
            error_category = "empty" if "empty" in _fmt_err.lower() else ("damaged" if "damaged" in _fmt_err.lower() else "unsupported")
            pipe_res = {"failed": True, "error": _fmt_err, "fields": []}
        elif _is_blank_document(local_proc_path):
            f.stage = "Failed"
            f.status = "Failed"
            f.doc_type = "Blank page"
            f.page_condition = "blank"
            f.error = "Blank page — no readable text or content found."
            f.check_reasons = "Blank page"
            f.finished_at = datetime.now(timezone.utc)
            safe_commit(db)
            logger.info(f"File {f.original_name} detected as Blank page in <15ms.")
            return
        elif _real_ext in (
            ".docx", ".doc", ".rtf", ".odt",
            ".xlsx", ".xls", ".csv", ".tsv", ".ods",
            ".txt", ".md", ".eml", ".msg",
            ".pptx", ".ppt", ".html", ".xml", ".json",
        ):
            _fmt_res = extract_text_and_tables_for_format(local_proc_path, _real_ext)
            if _fmt_res.get("error"):
                pipe_res = {"failed": True, "error": _fmt_res["error"], "fields": []}
            else:
                _att_ids: List[str] = []
                for _att_name, _att_bytes in (_fmt_res.get("attachments") or [])[:20]:
                    try:
                        _att_id = str(uuid.uuid4())
                        _att_safe = re.sub(r"[^a-zA-Z0-9_.-]", "_", _att_name or "attachment.bin")
                        _att_path = os.path.join(STORAGE_DIR, f"{_att_id}_{_att_safe}")
                        with open(_att_path, "wb") as _afp:
                            _afp.write(_att_bytes)
                        _att_sha = hashlib.sha256(_att_bytes).hexdigest()
                        _att_rec = FileModel(
                            id=_att_id,
                            batch_id=f.batch_id,
                            original_name=_att_name,
                            relative_path=f"{f.original_name}/{_att_name}",
                            stored_path=_att_path,
                            sha256=_att_sha,
                            status="Waiting",
                            stage="Waiting",
                        )
                        db.add(_att_rec)
                        _att_ids.append(_att_id)
                    except Exception:
                        pass
                if _att_ids:
                    with _sqlite_write_lock:
                        safe_commit(db)
                    _dispatch_files_to_pool(_att_ids)

                _ptxt = _fmt_res["pages_text"]
                _full_fmt_txt = "\n\n".join(str(v) for _, v in sorted(_ptxt.items()))
                _fmt_tables = _fmt_res.get("tables", [])
                _fmt_fields: List[Dict[str, Any]] = []
                _seen_kv = set()
                for _ln in _full_fmt_txt.splitlines():
                    _s = _ln.strip()
                    if ":" in _s and not _s.lower().startswith(("http:", "https:")):
                        _k, _v = _s.split(":", 1)
                        _k = _k.strip()
                        _v = _v.strip()
                        if _k and _v and len(_k) <= 60 and (_k.lower(), _v.lower()) not in _seen_kv:
                            _seen_kv.add((_k.lower(), _v.lower()))
                            _fmt_fields.append({
                                "label": _k,
                                "value": _v,
                                "confidence": 0.94,
                                "page": 1,
                                "section": "Extracted Details",
                                "structure_type": "label_value_pair",
                                "source": "text_layer",
                            })
                for _tbl in _fmt_tables:
                    _hdrs = _tbl.get("headers") or []
                    if len(_hdrs) == 2:
                        for _row in (_tbl.get("rows") or []):
                            if isinstance(_row, dict):
                                _vals = list(_row.values())
                                if len(_vals) == 2:
                                    _k = str(_vals[0] or "").strip()
                                    _v = str(_vals[1] or "").strip()
                                    if _k and _v and len(_k) <= 60 and (_k.lower(), _v.lower()) not in _seen_kv:
                                        _seen_kv.add((_k.lower(), _v.lower()))
                                        _fmt_fields.append({
                                            "label": _k,
                                            "value": _v,
                                            "confidence": 0.94,
                                            "page": 1,
                                            "section": "Table Key-Value",
                                            "structure_type": "label_value_pair",
                                            "source": "table_kv",
                                        })
                _fmt_doc_type = "Email / Message / Letter" if _real_ext in (".eml", ".msg") else "Document"
                _fmt_conf = 0.85
                _fmt_needs_rev = False
                _fmt_reasons: List[str] = []
                try:
                    from app.core.document_classifier import GeneralizedDocumentClassifier
                    _cls_res = GeneralizedDocumentClassifier().classify(
                        full_text=_full_fmt_txt,
                        fields=_fmt_fields,
                        table_rows=_fmt_tables,
                    )
                    if _cls_res.get("type"):
                        _fmt_doc_type = _cls_res["type"]
                        _fmt_conf = float(_cls_res.get("type_confidence") or 0.85)
                        _fmt_needs_rev = bool(_cls_res.get("needs_review", False))
                        _fmt_reasons = list(_cls_res.get("review_reasons") or [])
                except Exception:
                    pass
                pipe_res = {
                    "failed": False,
                    "status": "Done, check" if _fmt_needs_rev else "Done",
                    "needs_review": _fmt_needs_rev,
                    "review_reasons": _fmt_reasons,
                    "type": _fmt_doc_type,
                    "type_confidence": _fmt_conf,
                    "fields": _fmt_fields,
                    "tables": _fmt_tables,
                    "raw_text_by_page": _ptxt,
                    "full_text": _full_fmt_txt,
                    "page_quality": "clean (text layer)",
                    "page_conditions": [{"page": p, "condition": "clean (text layer)"} for p in sorted(_ptxt.keys())],
                }

        from app.core.privacy import is_external_ai_allowed

        fast_vision = False
        fast_pages = [1]
        if (
            pipe_res is None
            and os.getenv("FAST_EXTERNAL_VISION", "false").lower() in ("true", "1")
            and is_external_ai_allowed()
        ):
            if _fname_l.endswith((".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tiff", ".tif", ".heic")):
                fast_vision = True
                fast_pages = [1]
            elif _fname_l.endswith(".pdf"):
                try:
                    import fitz
                    with fitz.open(local_proc_path) as _fdoc:
                        if not _fdoc.needs_pass and len(_fdoc) > 0:
                            _sample_txt = sum(
                                len((_fdoc[i].get_text("text") or "").strip())
                                for i in range(min(len(_fdoc), 2))
                            )
                            if _sample_txt < 50:
                                fast_vision = True
                                fast_pages = list(range(1, min(len(_fdoc), 10) + 1))
                except Exception:
                    pass

        if fast_vision:
            try:
                from app.core.personal_details import extract_all_fields_single_pass
                _vis_fast = extract_all_fields_single_pass(
                    {p: "" for p in fast_pages},
                    local_proc_path,
                    page_nums=fast_pages,
                )
                if _vis_fast.get("fields") or _vis_fast.get("tables"):
                    pipe_res = {
                        "failed": False,
                        "status": "Done",
                        "needs_review": False,
                        "review_reasons": [],
                        "type": _vis_fast.get("document_type") or "Document",
                        "type_confidence": 0.85,
                        "fields": _vis_fast.get("fields", []),
                        "tables": _vis_fast.get("tables", []),
                        "raw_text_by_page": {},
                        "page_quality": "clean",
                        "page_conditions": [{"page": p, "condition": "vision_fast_path"} for p in fast_pages],
                        "fast_vision_result": _vis_fast,
                    }
                    logger.info(f"[{f.original_name}] FAST_EXTERNAL_VISION succeeded ({len(fast_pages)}p, {len(pipe_res['fields'])} fields)")
            except Exception as _fve:
                logger.warning(f"[{f.original_name}] FAST_EXTERNAL_VISION failed ({_fve}); falling back to local OCR")

        for attempt in ([] if pipe_res is not None else range(1, MAX_RETRIES + 1)):
            try:
                import concurrent.futures

                pipeline_engine = GeneralizedDocumentPipeline()
                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as tpool:
                    fut = tpool.submit(pipeline_engine.process_file, local_proc_path)
                    pipe_res = fut.result(timeout=timeout_sec)
                break
            except concurrent.futures.TimeoutError:
                last_error = f"Processing timed out after {timeout_sec}s"
                logger.warning(f"Timeout processing {f.original_name} (attempt {attempt}/{MAX_RETRIES})")
                if attempt == MAX_RETRIES:
                    error_category = "timeout"
                    break
            except PasswordProtectedException:
                error_category = "password"
                last_error = "This file is password protected."
                break
            except EmptyFileException:
                error_category = "empty"
                last_error = "This file is empty."
                break
            except DamagedFileException:
                error_category = "damaged"
                last_error = "file damaged"
                break
            except Exception as e:
                logger.error(f"Error reading file {file_id} (attempt {attempt}/{MAX_RETRIES}): {e}", exc_info=True)
                last_error = str(e)
                err_lower = str(e).lower()
                if "ocr" in err_lower or "image" in err_lower or "decode" in err_lower or "pixmap" in err_lower:
                    error_category = "image_ocr"
                elif "worker" in err_lower or "model" in err_lower or "unavailable" in err_lower or "pipeline" in err_lower:
                    error_category = "reader_unavailable"
                elif "corrupt" in err_lower or "damaged" in err_lower or "cannot open" in err_lower:
                    error_category = "damaged"
                else:
                    error_category = "image_ocr" if f.original_name.lower().endswith(('.png', '.jpg', '.jpeg', '.tiff', '.bmp', '.webp')) else "reader_unavailable"

                if attempt < MAX_RETRIES:
                    with _sqlite_write_lock:
                        f.stage = "Still reading"
                        f.status = f"Retrying ({attempt}/{MAX_RETRIES})"
                        f.check_reasons = f"Reading attempt {attempt} failed, retrying ({attempt}/{MAX_RETRIES})..."
                        safe_commit(db)
                    time.sleep(0.3)

        ocr_ms = round((time.perf_counter() - t_read) * 1000, 2)

        # Before marking a file "Could not read", retry with the vision model on the page image (only if external AI allowed)
        from app.core.privacy import is_external_ai_allowed

        if (pipe_res is None or pipe_res.get("failed") or (len(pipe_res.get("fields", [])) == 0 and not pipe_res.get("full_text", "").strip())) and error_category not in ("password", "empty", "damaged") and is_external_ai_allowed():
            try:
                from app.core.personal_details import extract_all_fields_single_pass
                _vis_res = extract_all_fields_single_pass({}, f.stored_path or "")
                if _vis_res.get("fields") or _vis_res.get("tables"):
                    for _vf in _vis_res.get("fields", []):
                        if float(_vf.get("confidence", 0.8)) < 0.85:
                            _vf["review"] = True
                    pipe_res = {
                        "failed": False,
                        "status": "Done, check",
                        "needs_review": True,
                        "review_reasons": ["Recovered via vision model from page image"],
                        "type": _vis_res.get("document_type") or "Document",
                        "type_confidence": 0.80,
                        "fields": _vis_res.get("fields", []),
                        "tables": _vis_res.get("tables", []),
                        "raw_text_by_page": {},
                        "page_quality": "low contrast / vision recovered",
                        "page_conditions": [{"page": 1, "condition": "vision recovered"}],
                    }
                    logger.info(f"[{f.original_name}] Vision recovery succeeded with {len(pipe_res['fields'])} fields")
            except Exception as _vre:
                logger.debug(f"[{f.original_name}] Vision recovery attempt failed: {_vre}")

        if pipe_res is None or pipe_res.get("failed") or (len(pipe_res.get("fields", [])) == 0 and not pipe_res.get("full_text", "").strip()):
            raw_err = pipe_res.get("error", "") if pipe_res else ""
            if "0°" in raw_err or "contrast" in raw_err.lower() or "readable text" in raw_err.lower() or not raw_err:
                clean_reason = "No readable text found on this page. It may be blank."
            else:
                clean_reason = raw_err
            if error_category == "password":
                clean_reason = "password protected file"
            elif error_category == "empty":
                clean_reason = "file is empty"
            elif error_category == "damaged":
                clean_reason = "file damaged"
            elif error_category == "reader_unavailable":
                clean_reason = "reader unavailable"
            elif error_category == "image_ocr":
                clean_reason = "text could not be read from the image"

            with _sqlite_write_lock:
                f.stage = "Failed"
                f.status = "Failed"
                f.doc_type = "Could not read"
                f.error = clean_reason
                f.check_reasons = clean_reason
                f.finished_at = datetime.now(timezone.utc)
                safe_commit(db)
            logger.info(f"File {f.original_name} failed reading: {clean_reason}")
            return

        def _clean_pg_text(val: Any) -> Any:
            if isinstance(val, str):
                return val.replace("\x00", "")
            elif isinstance(val, dict):
                return {k: _clean_pg_text(v) for k, v in val.items()}
            elif isinstance(val, list):
                return [_clean_pg_text(x) for x in val]
            return val

        f.page_count = len(pipe_res.get("page_conditions") or []) or len(pipe_res.get("raw_text_by_page") or {}) or 1
        f.doc_type = _clean_pg_text(pipe_res.get("type", "Document"))
        f.page_condition = _clean_pg_text(pipe_res.get("page_quality", "clean"))
        f.document_summary = _clean_pg_text(pipe_res.get("summary"))
        f.tags = json.dumps(_clean_pg_text(pipe_res.get("tags", [])))
        f.raw_text_by_page = json.dumps(_clean_pg_text(pipe_res.get("raw_text_by_page", {})))
        f.tables_data = json.dumps(_clean_pg_text(pipe_res.get("tables", [])))
        f.regions_data = json.dumps(_clean_pg_text(pipe_res.get("regions", [])))
        f.pipeline_version = pipe_res.get("pipeline_version", "2.3.0")
        f.registry_version = pipe_res.get("registry_version", "2.3.0")

        extracted_fields = pipe_res.get("fields", [])
        failed_pages_list: List[int] = []
        remaining_pages_list: List[int] = []
        page_limit_notice: Optional[str] = None
        try:
            from app.core.personal_details import (
                MULTIPAGE_LIMITS,
                extract_all_fields_single_pass,
                verify_personal_values_against_image,
            )
            _raw_pages = _clean_pg_text(pipe_res.get("raw_text_by_page", {})) or {}
            _pages_int = {int(k): str(v) for k, v in _raw_pages.items()} if isinstance(_raw_pages, dict) else {}
            all_pnums = sorted(_pages_int.keys()) or list(range(1, (f.page_count or 1) + 1))
            max_p = MULTIPAGE_LIMITS["MAX_PAGES_PER_RUN"]
            if len(all_pnums) > max_p:
                target_pnums = all_pnums[:max_p]
                remaining_pages_list = all_pnums[max_p:]
                page_limit_notice = f"Read {len(target_pnums)} of {len(all_pnums)} pages, limit reached"
            else:
                target_pnums = all_pnums

            def _on_page_progress(done_cnt: int, total_cnt: int, p_num: int, _pf: Any, _pt: Any) -> None:
                try:
                    with _sqlite_write_lock:
                        db.query(FileModel).filter(FileModel.id == f.id).update(
                            {"stage": f"Reading page {done_cnt} of {total_cnt}"},
                            synchronize_session=False,
                        )
                        safe_commit(db)
                except Exception:
                    pass

            if os.getenv("FAST_EXTERNAL_VISION", "false").lower() not in ("true", "1"):
                with _sqlite_write_lock:
                    db.query(FileModel).filter(FileModel.id == f.id).update(
                        {"stage": "Extracting details"},
                        synchronize_session=False,
                    )
                    safe_commit(db)

            t_ext0 = time.perf_counter()
            if pipe_res.get("fast_vision_result"):
                _sp_res = pipe_res["fast_vision_result"]
            else:
                _sp_res = extract_all_fields_single_pass(
                    _pages_int,
                    f.stored_path or "",
                    page_nums=target_pnums,
                    progress_cb=_on_page_progress,
                )
            extract_ms = round((time.perf_counter() - t_ext0) * 1000, 2)
            doc_type_mismatch_reason: Optional[str] = None
            failed_pages_list = list(_sp_res.get("failed_pages") or [])
            if _sp_res.get("document_type") and f.doc_type != "Could not read":
                _cls_dt = str(f.doc_type or "").strip()
                _sp_dt = str(_sp_res["document_type"]).strip()
                if _cls_dt and _sp_dt and _cls_dt.lower() != _sp_dt.lower() and _cls_dt.lower() not in ("general document", "document", "unknown", "not sure of the type"):
                    doc_type_mismatch_reason = f"Document type check: '{_cls_dt}' vs '{_sp_dt}'"
                f.doc_type = _sp_dt
            verify_ms = 0.0
            if _sp_res.get("fields"):
                t_ver0 = time.perf_counter()
                if os.getenv("FAST_EXTERNAL_VISION", "false").lower() not in ("true", "1"):
                    with _sqlite_write_lock:
                        db.query(FileModel).filter(FileModel.id == f.id).update(
                            {"stage": "Verifying values"},
                            synchronize_session=False,
                        )
                        safe_commit(db)
                    _sp_res["fields"] = verify_personal_values_against_image(
                        _sp_res["fields"],
                        stored_path=f.stored_path or "",
                        page_condition=f.page_condition or "",
                    )
                verify_ms = round((time.perf_counter() - t_ver0) * 1000, 2)
                # Preserve bounding boxes from layout_extractor when values match
                _bbox_by_val = {
                    str(pf.get("value") or "").strip().lower(): pf.get("bbox")
                    for pf in extracted_fields
                    if pf.get("bbox")
                }
                for sf in _sp_res["fields"]:
                    if not sf.get("bbox"):
                        sf["bbox"] = _bbox_by_val.get(str(sf.get("value") or "").strip().lower())
                extracted_fields = _sp_res["fields"]
            if _sp_res.get("tables"):
                f.tables_data = json.dumps(_clean_pg_text(_sp_res["tables"]))
        except Exception as _spe:
            logger.debug(f"Single-pass extraction fallback to layout_extractor: {_spe}")

        try:
            from app.core.extraction.pii_extractor import get_pii_extractor

            _raw_pages_for_pii = pipe_res.get("raw_text_by_page") or {}
            _full_text_for_pii = pipe_res.get("full_text") or "\n".join(
                str(v) for _, v in sorted(_raw_pages_for_pii.items())
            )
            _ocr_conf = float((pipe_res.get("ocr_result") and getattr(pipe_res.get("ocr_result"), "confidence", 0.0)) or pipe_res.get("ocr_confidence") or 0.0)
            _hybrid = get_pii_extractor().extract_and_enrich(
                existing_fields=extracted_fields,
                full_text=_full_text_for_pii,
                ocr_result=pipe_res.get("ocr_result"),
                document_id=str(f.id),
                ocr_provider=str(pipe_res.get("ocr_provider") or f.provider_name or "tesseract"),
                ocr_confidence=_ocr_conf,
                pages_text=_raw_pages_for_pii or None,
            )
            if _hybrid.get("fields"):
                extracted_fields = _hybrid["fields"]
        except Exception as _he:
            logger.warning(f"Hybrid PII enrichment skipped cleanly: {_he}")

        # Sort fields: keep top-to-bottom reading order intact
        sorted_details = extracted_fields

        full_doc_text = pipe_res.get("full_text", "")

        def _sanitize_label_and_value(lbl: str, val: str, doc_text: str = "") -> Tuple[str, str]:
            if not lbl and not val:
                return "", ""

            lbl = str(lbl or "").strip()
            val = str(val or "").strip()

            # Rule: Never append the words "document" or any source tag to a value
            val = re.sub(r"(?i)\s*\(?(?:document|read|ocr|source:\s*\w+)\)?\s*$", "", val).strip()
            val = re.sub(r"(?i)\s+document\s*$", "", val).strip()
            if val in ("-", '"-"', "'-'", "--", "N/A", "null"):
                val = ""

            # Rule: A label and its value must never be merged
            if ":" in lbl and not val:
                parts = lbl.split(":", 1)
                lbl = parts[0].strip()
                val = parts[1].strip()
            elif not lbl and ":" in val:
                parts = val.split(":", 1)
                before_w = parts[0].strip().split()
                if 1 <= len(before_w) <= 6:
                    lbl = parts[0].strip()
                    val = parts[1].strip()

            # Rule: no stray colons, dots or trailing text on a value or label
            lbl = re.sub(r"[\s:;.,\-_]+$", "", lbl).strip()
            lbl = re.sub(r"^[\s:;.,\-_•\*\d+\.]+", "", lbl).strip()

            val = re.sub(r"^[\s:;,\-_]+", "", val).strip()
            val = re.sub(r"[\s:;]+$", "", val).strip()

            if re.search(r"^\$?\d+[\d,.]*\.$", val) or re.search(r"^\d{4}[-/]\d{2}[-/]\d{2}\.$", val) or (len(val.split()) <= 3 and val.endswith(".") and not val.endswith("..")):
                val = val.rstrip(".")

            # Rule: A sender or company name must not be taken from a closing line such as a sign-off
            sign_off_re = re.compile(
                r"^(?:sincerely|best regards|warm regards|with regards|regards|yours truly|yours faithfully|yours sincerely|cheers|respectfully|thanking you|thanks and regards|warmly|cordially)[\s,:]*(.*)$",
                re.IGNORECASE
            )
            so_match_val = sign_off_re.match(val)
            if so_match_val:
                after_signoff = so_match_val.group(1).strip().strip(",.- ")
                if after_signoff:
                    if lbl in ("Company Name", "Company", "Organization", "Vendor", ""):
                        lbl = "Sender"
                    val = after_signoff
                else:
                    if lbl in ("Company Name", "Company", "Organization", "Vendor"):
                        lbl = "Closing"

            so_match_lbl = sign_off_re.match(lbl)
            if so_match_lbl:
                after_signoff = so_match_lbl.group(1).strip().strip(",.- ")
                if after_signoff and not val:
                    lbl = "Sender"
                    val = after_signoff
                else:
                    lbl = "Closing"

            return lbl, val

        new_fields = []
        for pos, d in enumerate(sorted_details):
            raw_lbl = _clean_pg_text(d.get("label", ""))
            raw_val = _clean_pg_text(d.get("value", ""))
            clean_lbl, clean_val = _sanitize_label_and_value(raw_lbl, raw_val, full_doc_text)
            meta_dict = {
                "value_confidence": d.get("value_confidence", d.get("confidence", 1.0)),
                "label_confidence": d.get("label_confidence"),
                "structure_type": d.get("structure_type", "label_value_pair"),
                "structure_group": d.get("structure_group", "fields"),
                "structure_confidence": d.get("structure_confidence", 1.0),
                "region_id": d.get("region_id"),
                "section": _clean_pg_text(d.get("section", "Overview")),
                "reading_order": d.get("reading_order", pos + 1),
                "reason": _clean_pg_text(d.get("reason", "")),
                "suggested_label": _clean_pg_text(d.get("suggested_label", "")),
                "alternatives": _clean_pg_text(d.get("alternatives", [])),
                "hint": _clean_pg_text(d.get("hint", "")),
                "grounding_span": _clean_pg_text(d.get("grounding_span")),
                "split_suggestion": d.get("split_suggestion"),
                "in_more_details": d.get("in_more_details", False),
                "is_promoted": d.get("is_promoted", True),
                "masked_value": _clean_pg_text(d.get("masked_value")),
                "is_personal": bool(d.get("is_personal", False)),
                "personal_category": d.get("personal_category"),
                "entity_type": d.get("entity_type"),
                "associated_person": d.get("associated_person") or d.get("person_group"),
                "person_group": d.get("person_group") or d.get("associated_person"),
                "added_by_app": bool(d.get("added_by_app", False)),
                "review": bool(d.get("review", False)),
                "check_reason": _clean_pg_text(d.get("check_reason")) or (
                    f"Low confidence ({round(float(d.get('confidence', 1.0)) * 100)}%)" if float(d.get("confidence", 1.0)) < 0.85 else None
                ),
                "ocr_alternative": _clean_pg_text(d.get("ocr_alternative")),
                "evidence": d.get("evidence"),
                "validation_status": d.get("validation_status"),
            }
            new_fields.append(FieldModel(
                file_id=f.id,
                label=clean_lbl,
                original_label=_clean_pg_text(d.get("original_label", clean_lbl)),
                value=clean_val,
                original_value=_clean_pg_text(d.get("original_value", clean_val)),
                confidence=float(d.get("confidence", 1.0)),
                source=d.get("source", "document"),
                position=pos,
                page=d.get("page", 1),
                bbox=json.dumps(d.get("bbox")) if d.get("bbox") else None,
                is_sensitive=bool(d.get("is_sensitive", False)),
                detector_tag=d.get("detector_tag"),
                meta_info=json.dumps(_clean_pg_text(meta_dict)),
            ))

        final_status = "Done, check" if (pipe_res.get("needs_review") or locals().get("doc_type_mismatch_reason")) else "Done"
        _reasons_list = list(pipe_res.get("review_reasons") or [])
        if locals().get("doc_type_mismatch_reason"):
            _reasons_list.append(locals()["doc_type_mismatch_reason"])
        final_reasons = "; ".join(_reasons_list) if _reasons_list else None
        if failed_pages_list:
            inc_msg = f"Incomplete: pages {', '.join(map(str, failed_pages_list))} failed"
            final_status = inc_msg
            final_reasons = f"{inc_msg}; {final_reasons}" if final_reasons else inc_msg
        elif page_limit_notice:
            final_reasons = f"{page_limit_notice}; {final_reasons}" if final_reasons else page_limit_notice
        if final_status == "Done, check" and not final_reasons:
            final_reasons = "Low confidence details require verification"

        total_ms = round((time.perf_counter() - t0) * 1000, 2)

        # Generate page 1 PNG preview bytes and store in Postgres preview_data
        try:
            import base64
            if pipe_res.get("preview_bytes"):
                f.preview_data = base64.b64encode(pipe_res["preview_bytes"]).decode('ascii')
            elif not f.preview_data and os.path.exists(f.stored_path):
                p_bytes = render_page_to_png_bytes(f.stored_path, page_num=1, dpi=120)
                if p_bytes:
                    f.preview_data = base64.b64encode(p_bytes).decode('ascii')
        except Exception as pe:
            logger.warning(f"Could not generate preview_data for {f.original_name}: {pe}")

        sens_count = sum(1 for x in new_fields if getattr(x, 'is_sensitive', False))
        logical_docs = pipe_res.get("logical_documents", [])

        if len(logical_docs) > 1:
            split_msg = f"{len(logical_docs)} documents found in this file"
            final_reasons = split_msg

            # Partition Document 1
            doc1_info = logical_docs[0]
            doc1_pages = set(range(doc1_info["start_page"], doc1_info["end_page"] + 1))
            doc1_fields = [fld for fld in new_fields if fld.page in doc1_pages]
            base_name = f.original_name.split(" (Document ")[0]
            f.original_name = f"{base_name} (Document 1 of {len(logical_docs)})"
            f.doc_type = doc1_info["type"]
            f.check_reasons = split_msg
            f.status = final_status

            extra_files = []
            extra_fields = []
            for d_idx, ldoc in enumerate(logical_docs[1:], start=2):
                sub_pages = set(range(ldoc["start_page"], ldoc["end_page"] + 1))
                sub_id = str(uuid.uuid4())
                sub_preview = None
                try:
                    p_bytes = render_page_to_png_bytes(f.stored_path, page_num=ldoc["start_page"], dpi=120)
                    if p_bytes:
                        sub_preview = base64.b64encode(p_bytes).decode('ascii')
                except Exception:
                    pass

                sub_f = FileModel(
                    id=sub_id,
                    batch_id=f.batch_id,
                    original_name=f"{base_name} (Document {d_idx} of {len(logical_docs)})",
                    stored_path=f.stored_path,
                    doc_type=ldoc["type"],
                    stage="Done",
                    status=final_status,
                    error=None,
                    check_reasons=split_msg,
                    preview_data=sub_preview,
                    finished_at=datetime.now(timezone.utc),
                )
                extra_files.append(sub_f)

                for pos_idx, fld in enumerate(new_fields):
                    if fld.page in sub_pages:
                        extra_fields.append(FieldModel(
                            file_id=sub_id,
                            label=fld.label,
                            original_label=fld.original_label,
                            value=fld.value,
                            original_value=fld.original_value,
                            confidence=fld.confidence,
                            source=fld.source,
                            position=pos_idx + 1,
                            page=fld.page,
                            bbox=fld.bbox,
                            is_sensitive=fld.is_sensitive,
                            detector_tag=fld.detector_tag,
                            meta_info=fld.meta_info,
                        ))

            with _sqlite_write_lock:
                db.query(FieldModel).filter(FieldModel.file_id == f.id).delete()
                db.add_all(doc1_fields)
                db.add_all(extra_files)
                db.add_all(extra_fields)
                f.stage = "Done"
                f.error = None
                f.finished_at = datetime.now(timezone.utc)
                safe_commit(db)
        else:
            with _sqlite_write_lock:
                db.query(FieldModel).filter(FieldModel.file_id == f.id).delete()
                db.add_all(new_fields)
                f.stage = "Done"
                f.status = final_status
                f.error = None
                f.check_reasons = final_reasons
                f.finished_at = datetime.now(timezone.utc)
                _pd_items = []
                for fld in new_fields:
                    try:
                        _m = json.loads(fld.meta_info) if fld.meta_info else {}
                    except Exception:
                        _m = {}
                    if _m.get("is_personal"):
                        _pd_items.append({
                            "label": fld.label,
                            "type": fld.label,
                            "value": fld.value,
                            "masked_value": _m.get("masked_value") or fld.value,
                            "is_sensitive": bool(fld.is_sensitive),
                            "category": _m.get("personal_category") or "Identity",
                            "personal_category": _m.get("personal_category") or "Identity",
                            "person_group": _m.get("person_group"),
                            "page": fld.page or 1,
                            "confidence": float(fld.confidence or 0.90),
                            "review": bool(_m.get("review", False) or float(fld.confidence or 0.90) < 0.85),
                            "check_reason": _m.get("check_reason") or (
                                f"Low confidence ({round(float(fld.confidence or 0.90) * 100)}%)"
                                if (_m.get("review") or float(fld.confidence or 0.90) < 0.85)
                                else None
                            ),
                            "ocr_alternative": _m.get("ocr_alternative"),
                            "evidence": _m.get("evidence"),
                            "validation_status": _m.get("validation_status"),
                        })

                _timings_payload = {
                    "queue_wait_ms": queue_wait_ms,
                    "total_ms": total_ms,
                    "provider": "generalized_pipeline",
                    "ocr_provider": pipe_res.get("ocr_provider") or f.provider_name or "local_ocr",
                    "fallback_triggered": bool(pipe_res.get("fallback_triggered", False)),
                    "details_count": len(new_fields),
                    "sensitive_count": sens_count,
                    "type_confidence": pipe_res.get("type_confidence", 0.95),
                    "top_candidates": pipe_res.get("top_candidates", []),
                    "best_guess": pipe_res.get("best_guess", {"type": f.doc_type, "score": pipe_res.get("type_confidence", 0.95)}),
                    "second_guess": pipe_res.get("second_guess", None),
                    "type_explanation": pipe_res.get("type_explanation", ""),
                    "personal_details_cache_v3": _pd_items,
                    "failed_pages": failed_pages_list,
                    "remaining_pages": remaining_pages_list,
                    "page_limit_notice": page_limit_notice,
                    "page_read_info": pipe_res.get("page_read_info", []),
                    "stage_breakdown_ms": {
                        "render_ocr_ms": ocr_ms,
                        "extract_ms": locals().get("extract_ms", 0.0),
                        "verify_ms": locals().get("verify_ms", 0.0),
                        "total_ms": total_ms,
                    },
                }
                logger.info(
                    f"[{f.original_name}] stages_ms render_ocr={ocr_ms} extract={locals().get('extract_ms', 0.0)} "
                    f"verify={locals().get('verify_ms', 0.0)} total={total_ms} pages={f.page_count}"
                )
                f.stage_timings = json.dumps(_timings_payload)
                safe_commit(db)

        # Ephemeral storage cleanup: keep file for zip export if ALLOW_LOCAL_EXPORT is True
        app_settings = get_app_settings()
        if getattr(app_settings, "DELETE_UPLOAD_AFTER_PROCESSING", False) and not getattr(app_settings, "ALLOW_LOCAL_EXPORT", True):
            if os.path.exists(f.stored_path):
                try:
                    os.remove(f.stored_path)
                    logger.debug(f"Purged ephemeral file from disk: {f.stored_path}")
                except Exception as de:
                    logger.debug(f"Could not remove temporary uploaded file {f.stored_path}: {de}")

        logger.info(f"File {f.original_name} completed in {total_ms}ms: {len(new_fields)} details ({sens_count} sensitive).")

    except Exception as e:
        logger.error(f"Error processing file {file_id}: {e}", exc_info=True)
        if f:
            f.stage = "Failed"
            f.status = "Failed"
            f.doc_type = "Could not read"
            f.error = "reader unavailable"
            f.check_reasons = "reader unavailable"
            f.finished_at = datetime.now(timezone.utc)
            try:
                safe_commit(db)
            except Exception:
                pass
    finally:
        reset_user_external_ai(_privacy_token)
        if "is_temp_dl" in locals() and is_temp_dl and "local_proc_path" in locals() and os.path.exists(local_proc_path):
            try:
                os.remove(local_proc_path)
            except OSError:
                pass
        try:
            from app.core.memory_monitor import release_unused_models_if_needed
            release_unused_models_if_needed()
        except Exception:
            pass
        db.close()


def process_batch_background(batch_id: str):
    """Process files in a batch concurrently with worker pool for high speed."""
    import concurrent.futures
    import time
    from sqlalchemy.orm import sessionmaker

    engine = init_db()
    SessionLocal = sessionmaker(bind=engine)
    db = SessionLocal()
    try:
        files = db.query(FileModel).filter(FileModel.batch_id == batch_id).all()
        file_ids = [f.id for f in files]
    finally:
        reset_user_external_ai(_privacy_token)
        if "is_temp_dl" in locals() and is_temp_dl and "local_proc_path" in locals() and os.path.exists(local_proc_path):
            try:
                os.remove(local_proc_path)
            except OSError:
                pass
        try:
            from app.core.memory_monitor import release_unused_models_if_needed
            release_unused_models_if_needed()
        except Exception:
            pass
        db.close()

    if not file_ids:
        return

    # Models load strictly on-demand inside each stage (PaddleOCR only for scanned pages,
    # TrOCR only on fallback, GLiNER only during PII/classification, BGE only for semantic search).

    # Prioritize smaller / faster files first so initial results appear within seconds
    db_sort = SessionLocal()
    try:
        rows = db_sort.query(FileModel).filter(FileModel.batch_id == batch_id).all()
        rows.sort(key=lambda r: os.path.getsize(r.stored_path) if (r.stored_path and os.path.exists(r.stored_path)) else 0)
        file_ids = [r.id for r in rows]
    finally:
        db_sort.close()

    # Controlled concurrency across 4 workers
    workers = 4

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
        futures = []
        for fid in file_ids:
            with _dispatch_lock:
                if fid in _dispatched_file_ids:
                    continue
                _dispatched_file_ids.add(fid)
            check_db = SessionLocal()
            try:
                b_exists = check_db.query(BatchModel).filter(BatchModel.id == batch_id).first()
                if not b_exists:
                    break
            finally:
                check_db.close()

            futures.append(executor.submit(process_file_background, fid))

        if futures:
            concurrent.futures.wait(futures)


@router.post("/batches", status_code=status.HTTP_201_CREATED)
def create_batch(
    files: Optional[List[UploadFile]] = File(None),
    relative_paths: Optional[str] = Form(None),
    batch_name: Optional[str] = Form(None),
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        os.makedirs(STORAGE_DIR, exist_ok=True)
        rel_list: List[str] = []
        rel_dict: Dict[str, str] = {}
        if relative_paths:
            try:
                parsed = json.loads(relative_paths)
                if isinstance(parsed, list):
                    rel_list = [str(x) for x in parsed]
                elif isinstance(parsed, dict):
                    rel_dict = {str(k): str(v) for k, v in parsed.items()}
            except Exception:
                rel_list = []
                rel_dict = {}

        from app.core.retention import get_retention_policy
        pol = get_retention_policy(db)
        r_days = pol.get("retention_days")
        exp_at = (datetime.now(timezone.utc) + timedelta(days=int(r_days))) if r_days else None
        b_name = batch_name or (f"Batch · {len(files)} files" if files else "New Batch")
        batch = BatchModel(user_id=user.id, name=b_name, retention_days=r_days, expires_at=exp_at)
        db.add(batch)
        safe_commit(db)
        db.refresh(batch)

        if not files:
            return {
                "id": batch.id,
                "name": batch.name,
                "file_count": 0,
                "created_at": batch.created_at.isoformat() if batch.created_at else None,
            }

        saved_files = []
        failed_upload_records = []
        max_batch_bytes = _get_max_batch_bytes()
        cumulative_bytes = _get_batch_existing_bytes(db, batch.id)
        existing_file_count = db.query(FileModel).filter(FileModel.batch_id == batch.id).count()
        scanner = get_virus_scanner()

        def _record_rejected_file(orig_name: str, rel_p: str, reason: str, spath: Optional[str] = None, fsha: Optional[str] = None) -> None:
            rec = FileModel(
                id=str(uuid.uuid4()),
                batch_id=batch.id,
                original_name=orig_name,
                relative_path=rel_p,
                stored_path=spath or "",
                sha256=fsha or "",
                status="Failed",
                stage="Failed",
                doc_type="Could not read",
                error=reason,
                check_reasons=reason,
                finished_at=datetime.now(timezone.utc),
            )
            db.add(rec)
            failed_upload_records.append(rec)

        for idx, upload in enumerate(files):
            filename = upload.filename or ""
            ext = os.path.splitext(filename)[1].lower()
            if existing_file_count + len(saved_files) >= MAX_FILES_PER_BATCH:
                _record_rejected_file(filename or "file", filename, f"Batch exceeds {MAX_FILES_PER_BATCH} files limit")
                continue
            if ext in FORBIDDEN_EXTENSIONS or ext not in SUPPORTED_EXTENSIONS:
                _record_rejected_file(filename or "file", filename, "This file type is not supported")
                continue

            safe_filename = re.sub(r"[^a-zA-Z0-9_.-]", "_", upload.filename or "doc")
            if len(safe_filename) > 100:
                _stem, _sext = os.path.splitext(safe_filename)
                safe_filename = f"{_stem[:85]}{_sext[:15]}"
            clean_original_name = re.sub(r"\.\.+", "", os.path.basename(filename or safe_filename)).lstrip("._") or "document.pdf"
            file_id = str(uuid.uuid4())
            stored_path = os.path.join(STORAGE_DIR, f"{file_id}_{safe_filename}")

            remaining_bytes = max(0, max_batch_bytes - cumulative_bytes)
            per_file_cap = min(remaining_bytes, MAX_FILE_BYTES)
            file_size, sha256 = _stream_save_upload(upload, stored_path, per_file_cap)
            cumulative_bytes += file_size

            # Real magic-byte check & virus scan
            real_ext, fmt_err = detect_real_format(stored_path, filename)
            if fmt_err:
                _record_rejected_file(clean_original_name, filename, fmt_err, stored_path, sha256)
                continue

            if file_size <= 25 * 1024 * 1024:
                try:
                    with open(stored_path, "rb") as sfp:
                        is_clean, virus_name = scanner.scan(sfp.read())
                    if not is_clean:
                        try:
                            os.remove(stored_path)
                        except OSError:
                            pass
                        _record_rejected_file(clean_original_name, filename, f"Malware signature detected: {virus_name}", None, sha256)
                        continue
                except Exception:
                    pass

            if real_ext == ".zip":
                inner_files, zip_err = unpack_zip_safely(stored_path, STORAGE_DIR)
                if zip_err:
                    _record_rejected_file(clean_original_name, filename, zip_err, stored_path, sha256)
                    continue
                for member_rel, member_path in inner_files:
                    m_ext = os.path.splitext(member_rel)[1].lower()
                    m_real, m_err = detect_real_format(member_path, member_rel)
                    if m_err or (m_ext not in SUPPORTED_EXTENSIONS and m_real not in SUPPORTED_EXTENSIONS):
                        _record_rejected_file(os.path.basename(member_rel), f"{filename}/{member_rel}", m_err or "This file type is not supported", member_path, None)
                        continue
                    with open(member_path, "rb") as mfp:
                        m_bytes = mfp.read()
                    m_sha = hashlib.sha256(m_bytes).hexdigest()
                    m_rec = FileModel(
                        id=str(uuid.uuid4()),
                        batch_id=batch.id,
                        original_name=os.path.basename(member_rel),
                        relative_path=f"{filename}/{member_rel}",
                        stored_path=member_path,
                        sha256=m_sha,
                        status="Waiting",
                        stage="Waiting",
                    )
                    db.add(m_rec)
                    saved_files.append(m_rec)
                continue

            mismatch_note = None
            norm_ext = ".jpg" if ext == ".jpeg" else (".tiff" if ext == ".tif" else ext)
            norm_real = ".jpg" if real_ext == ".jpeg" else (".tiff" if real_ext == ".tif" else real_ext)
            if norm_real and norm_ext and norm_real != norm_ext and norm_real not in ("unknown", "empty", "damaged", "forbidden"):
                mismatch_note = f"Detected real type: {real_ext} (uploaded as {ext})"

            earlier_in_batch = next((sf for sf in saved_files if sf.sha256 == sha256), None)
            if earlier_in_batch:
                dup_name = earlier_in_batch.original_name
            else:
                dup_file = (
                    db.query(FileModel)
                    .join(BatchModel, BatchModel.id == FileModel.batch_id)
                    .filter(
                        FileModel.sha256 == sha256,
                        BatchModel.user_id == user.id,
                    )
                    .order_by(FileModel.created_at.asc())
                    .first()
                )
                dup_name = dup_file.original_name if dup_file else None

            if idx < len(rel_list):
                rel_path = rel_list[idx]
            elif filename in rel_dict:
                rel_path = rel_dict[filename]
            elif safe_filename in rel_dict:
                rel_path = rel_dict[safe_filename]
            else:
                rel_path = filename

            file_record = FileModel(
                id=file_id,
                batch_id=batch.id,
                original_name=clean_original_name,
                relative_path=rel_path,
                stored_path=stored_path,
                sha256=sha256,
                status="Waiting",
                stage="Waiting",
                duplicate_of=dup_name,
                check_reasons=mismatch_note,
            )
            db.add(file_record)
            saved_files.append(file_record)

        safe_commit(db)

        if saved_files:
            sorted_saved = sorted(
                saved_files,
                key=lambda r: os.path.getsize(r.stored_path) if (r.stored_path and os.path.exists(r.stored_path)) else 0,
            )
            _dispatch_files_to_pool([sf.id for sf in sorted_saved])

        return {
            "id": batch.id,
            "name": batch.name,
            "file_count": len(saved_files),
            "created_at": batch.created_at.isoformat() if batch.created_at else None,
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error creating batch: {e}", exc_info=True)
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to create batch: {str(e)}")


@router.post("/batches/{batch_id}/files", status_code=status.HTTP_201_CREATED)
def append_files_to_batch(
    batch_id: str,
    files: List[UploadFile] = File(...),
    relative_paths: Optional[str] = Form(None),
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        os.makedirs(STORAGE_DIR, exist_ok=True)
        batch = db.query(BatchModel).filter(BatchModel.id == batch_id, BatchModel.user_id == user.id).first()
        if not batch:
            raise HTTPException(status_code=404, detail="Batch not found")

        rel_list: List[str] = []
        rel_dict: Dict[str, str] = {}
        if relative_paths:
            try:
                parsed = json.loads(relative_paths)
                if isinstance(parsed, list):
                    rel_list = [str(x) for x in parsed]
                elif isinstance(parsed, dict):
                    rel_dict = {str(k): str(v) for k, v in parsed.items()}
            except Exception:
                rel_list = []
                rel_dict = {}

        saved_files = []
        failed_upload_records = []
        max_batch_bytes = _get_max_batch_bytes()
        cumulative_bytes = _get_batch_existing_bytes(db, batch.id)
        existing_file_count = db.query(FileModel).filter(FileModel.batch_id == batch.id).count()
        scanner = get_virus_scanner()

        def _record_rejected_file(orig_name: str, rel_p: str, reason: str, spath: Optional[str] = None, fsha: Optional[str] = None) -> None:
            rec = FileModel(
                id=str(uuid.uuid4()),
                batch_id=batch.id,
                original_name=orig_name,
                relative_path=rel_p,
                stored_path=spath or "",
                sha256=fsha or "",
                status="Failed",
                stage="Failed",
                doc_type="Could not read",
                error=reason,
                check_reasons=reason,
                finished_at=datetime.now(timezone.utc),
            )
            db.add(rec)
            failed_upload_records.append(rec)

        for idx, upload in enumerate(files):
            filename = upload.filename or ""
            ext = os.path.splitext(filename)[1].lower()
            if existing_file_count + len(saved_files) >= MAX_FILES_PER_BATCH:
                _record_rejected_file(filename or "file", filename, f"Batch exceeds {MAX_FILES_PER_BATCH} files limit")
                continue
            if ext in FORBIDDEN_EXTENSIONS or ext not in SUPPORTED_EXTENSIONS:
                _record_rejected_file(filename or "file", filename, "This file type is not supported")
                continue

            safe_filename = re.sub(r"[^a-zA-Z0-9_.-]", "_", upload.filename or "doc")
            if len(safe_filename) > 100:
                _stem, _sext = os.path.splitext(safe_filename)
                safe_filename = f"{_stem[:85]}{_sext[:15]}"
            clean_original_name = re.sub(r"\.\.+", "", os.path.basename(filename or safe_filename)).lstrip("._") or "document.pdf"
            file_id = str(uuid.uuid4())
            stored_path = os.path.join(STORAGE_DIR, f"{file_id}_{safe_filename}")

            remaining_bytes = max(0, max_batch_bytes - cumulative_bytes)
            per_file_cap = min(remaining_bytes, MAX_FILE_BYTES)
            file_size, sha256 = _stream_save_upload(upload, stored_path, per_file_cap)
            cumulative_bytes += file_size

            # Real magic-byte check & virus scan
            real_ext, fmt_err = detect_real_format(stored_path, filename)
            if fmt_err:
                _record_rejected_file(clean_original_name, filename, fmt_err, stored_path, sha256)
                continue

            if file_size <= 25 * 1024 * 1024:
                try:
                    with open(stored_path, "rb") as sfp:
                        is_clean, virus_name = scanner.scan(sfp.read())
                    if not is_clean:
                        try:
                            os.remove(stored_path)
                        except OSError:
                            pass
                        _record_rejected_file(clean_original_name, filename, f"Malware signature detected: {virus_name}", None, sha256)
                        continue
                except Exception:
                    pass

            if real_ext == ".zip":
                inner_files, zip_err = unpack_zip_safely(stored_path, STORAGE_DIR)
                if zip_err:
                    _record_rejected_file(clean_original_name, filename, zip_err, stored_path, sha256)
                    continue
                for member_rel, member_path in inner_files:
                    m_ext = os.path.splitext(member_rel)[1].lower()
                    m_real, m_err = detect_real_format(member_path, member_rel)
                    if m_err or (m_ext not in SUPPORTED_EXTENSIONS and m_real not in SUPPORTED_EXTENSIONS):
                        _record_rejected_file(os.path.basename(member_rel), f"{filename}/{member_rel}", m_err or "This file type is not supported", member_path, None)
                        continue
                    with open(member_path, "rb") as mfp:
                        m_bytes = mfp.read()
                    m_sha = hashlib.sha256(m_bytes).hexdigest()
                    m_rec = FileModel(
                        id=str(uuid.uuid4()),
                        batch_id=batch.id,
                        original_name=os.path.basename(member_rel),
                        relative_path=f"{filename}/{member_rel}",
                        stored_path=member_path,
                        sha256=m_sha,
                        status="Waiting",
                        stage="Waiting",
                    )
                    db.add(m_rec)
                    saved_files.append(m_rec)
                continue

            mismatch_note = None
            norm_ext = ".jpg" if ext == ".jpeg" else (".tiff" if ext == ".tif" else ext)
            norm_real = ".jpg" if real_ext == ".jpeg" else (".tiff" if real_ext == ".tif" else real_ext)
            if norm_real and norm_ext and norm_real != norm_ext and norm_real not in ("unknown", "empty", "damaged", "forbidden"):
                mismatch_note = f"Detected real type: {real_ext} (uploaded as {ext})"

            earlier_in_batch = next((sf for sf in saved_files if sf.sha256 == sha256), None)
            if earlier_in_batch:
                dup_name = earlier_in_batch.original_name
            else:
                dup_file = (
                    db.query(FileModel)
                    .join(BatchModel, BatchModel.id == FileModel.batch_id)
                    .filter(
                        FileModel.sha256 == sha256,
                        BatchModel.user_id == user.id,
                    )
                    .order_by(FileModel.created_at.asc())
                    .first()
                )
                dup_name = dup_file.original_name if dup_file else None

            if idx < len(rel_list):
                rel_path = rel_list[idx]
            elif filename in rel_dict:
                rel_path = rel_dict[filename]
            elif safe_filename in rel_dict:
                rel_path = rel_dict[safe_filename]
            else:
                rel_path = filename

            file_record = FileModel(
                id=file_id,
                batch_id=batch.id,
                original_name=clean_original_name,
                relative_path=rel_path,
                stored_path=stored_path,
                sha256=sha256,
                status="Waiting",
                stage="Waiting",
                duplicate_of=dup_name,
                check_reasons=mismatch_note,
            )
            db.add(file_record)
            saved_files.append(file_record)

        safe_commit(db)

        total_count = db.query(FileModel).filter(FileModel.batch_id == batch.id).count()
        batch.name = f"Batch · {total_count} files"
        safe_commit(db)

        # Start processing newly arrived chunk immediately while remaining files upload
        if saved_files:
            sorted_saved = sorted(
                saved_files,
                key=lambda r: os.path.getsize(r.stored_path) if (r.stored_path and os.path.exists(r.stored_path)) else 0,
            )
            _dispatch_files_to_pool([sf.id for sf in sorted_saved])

        return {
            "batch_id": batch.id,
            "added_count": len(saved_files),
            "total_count": total_count,
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error appending files to batch {batch_id}: {e}", exc_info=True)
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to append files: {str(e)}")


class PresignUploadRequest(BaseModel):
    filename: str
    size_bytes: int
    content_type: str = "application/octet-stream"


class CompleteDirectUploadRequest(BaseModel):
    file_id: str
    object_key: str
    filename: str
    relative_path: Optional[str] = None
    sha256: Optional[str] = None


@router.post("/batches/{batch_id}/presign")
def presign_batch_file_upload(
    batch_id: str,
    payload: PresignUploadRequest,
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Generate a presigned Cloudflare R2 PUT URL for direct browser upload when STORAGE_BACKEND=s3."""
    batch = db.query(BatchModel).filter(BatchModel.id == batch_id, BatchModel.user_id == user.id).first()
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")

    settings = get_app_settings()
    if getattr(settings, "STORAGE_BACKEND", "local").lower() not in ("s3", "minio"):
        return {"direct_upload": False}

    ext = os.path.splitext(payload.filename or "")[1].lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise HTTPException(status_code=400, detail=f"Unsupported file type: {ext or 'unknown'}")

    if payload.size_bytes <= 0:
        raise HTTPException(status_code=400, detail="File size must be greater than 0 bytes")

    max_batch_bytes = _get_max_batch_bytes()
    cumulative_bytes = _get_batch_existing_bytes(db, batch.id)
    if cumulative_bytes + payload.size_bytes > max_batch_bytes:
        raise HTTPException(status_code=413, detail="Combined batch size exceeds the 500 MB limit.")

    from app.adapters.storage import S3Storage

    adapter = S3Storage()
    file_id = str(uuid.uuid4())
    safe_filename = re.sub(r"[^a-zA-Z0-9_.-]", "_", payload.filename or "doc")
    object_key = f"batches/{user.id}/{batch.id}/{file_id}_{safe_filename}"
    upload_url = adapter.generate_presigned_put_url(object_key, content_type=payload.content_type or "application/octet-stream")
    return {
        "direct_upload": True,
        "file_id": file_id,
        "object_key": object_key,
        "upload_url": upload_url,
        "content_type": payload.content_type or "application/octet-stream",
    }


@router.post("/batches/{batch_id}/files/complete", status_code=status.HTTP_201_CREATED)
def complete_direct_r2_upload(
    batch_id: str,
    payload: CompleteDirectUploadRequest,
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Register a directly uploaded R2 object in the batch and dispatch it for processing."""
    batch = db.query(BatchModel).filter(BatchModel.id == batch_id, BatchModel.user_id == user.id).first()
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")

    expected_prefix = f"batches/{user.id}/{batch.id}/"
    if not payload.object_key.startswith(expected_prefix):
        raise HTTPException(status_code=403, detail="Invalid object key for this batch")

    from app.adapters.storage import S3Storage

    adapter = S3Storage()
    if not adapter.exists(payload.object_key):
        raise HTTPException(status_code=400, detail="Uploaded object not found in storage")

    obj_size = adapter.get_object_size(payload.object_key)
    max_batch_bytes = _get_max_batch_bytes()
    if _get_batch_existing_bytes(db, batch.id) + obj_size > max_batch_bytes:
        adapter.delete(payload.object_key)
        raise HTTPException(status_code=413, detail="Combined batch size exceeds the 500 MB limit.")

    clean_name = re.sub(r"\.\.+", "", os.path.basename(payload.filename)).lstrip("._") or "document.pdf"
    sha256_val = payload.sha256 or hashlib.sha256(f"{payload.object_key}:{obj_size}".encode("utf-8")).hexdigest()
    file_record = FileModel(
        id=payload.file_id,
        batch_id=batch.id,
        original_name=clean_name,
        relative_path=payload.relative_path or payload.filename,
        stored_path=f"s3://{adapter.bucket}/{payload.object_key}",
        sha256=sha256_val,
        status="Waiting",
        stage="Waiting",
    )
    db.add(file_record)
    safe_commit(db)

    total_count = db.query(FileModel).filter(FileModel.batch_id == batch.id).count()
    batch.name = f"Batch · {total_count} files"
    safe_commit(db)

    _dispatch_files_to_pool([file_record.id])
    return {"batch_id": batch.id, "file_id": file_record.id, "total_count": total_count}


@router.post("/batches/{batch_id}/start")
def start_batch_processing(
    batch_id: str,
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    batch = db.query(BatchModel).filter(BatchModel.id == batch_id, BatchModel.user_id == user.id).first()
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")

    thread = threading.Thread(target=process_batch_background, args=(batch.id,), daemon=True)
    thread.start()
    return {"message": "Processing started", "batch_id": batch.id}


@router.get("/batches")
def list_batches(
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    from sqlalchemy import case, func

    batches = (
        db.query(BatchModel)
        .filter(BatchModel.user_id == user.id)
        .order_by(BatchModel.created_at.desc())
        .all()
    )
    if not batches:
        return []

    batch_ids = [b.id for b in batches]
    stats_rows = (
        db.query(
            FileModel.batch_id,
            func.count(FileModel.id),
            func.sum(case((FileModel.stage == "Done", 1), else_=0)),
            func.sum(case((FileModel.stage == "Failed", 1), else_=0)),
            func.max(FileModel.finished_at),
        )
        .filter(FileModel.batch_id.in_(batch_ids))
        .group_by(FileModel.batch_id)
        .all()
    )
    stats_map = {bid: (int(tot or 0), int(dn or 0), int(fl or 0), max_fin) for bid, tot, dn, fl, max_fin in stats_rows}
    name_rows = (
        db.query(FileModel.batch_id, FileModel.original_name)
        .filter(FileModel.batch_id.in_(batch_ids))
        .order_by(FileModel.created_at.asc())
        .all()
    )
    names_map: Dict[str, List[str]] = {}
    for bid, orig_name in name_rows:
        if orig_name:
            names_map.setdefault(bid, []).append(orig_name)

    last_sent_map: Dict[str, Tuple[str, str, str, Optional[str], Optional[str]]] = {}
    try:
        audit_rows = (
            db.query(
                SendAuditModel.batch_id,
                SendAuditModel.recipient_email,
                SendAuditModel.created_at,
                SendAuditModel.delivery_status,
                SendAuditModel.delivery_detail,
                SendAuditModel.delivered_at,
            )
            .filter(SendAuditModel.batch_id.in_(batch_ids), SendAuditModel.status == "success")
            .order_by(SendAuditModel.created_at.desc())
            .all()
        )
        for bid, rec_em, sat, d_stat, d_det, d_at in audit_rows:
            if bid not in last_sent_map and sat is not None:
                sat_dt = sat if sat.tzinfo else sat.replace(tzinfo=timezone.utc)
                dat_iso = None
                if d_at is not None:
                    dat_dt = d_at if d_at.tzinfo else d_at.replace(tzinfo=timezone.utc)
                    dat_iso = dat_dt.isoformat()
                last_sent_map[bid] = (rec_em, sat_dt.isoformat(), d_stat or "Accepted", d_det, dat_iso)
    except Exception:
        pass

    result = []
    for b in batches:
        total, done, failed, max_fin = stats_map.get(b.id, (0, 0, 0, None))
        fnames = names_map.get(b.id, [])
        completed_at = None
        duration_sec = None
        if total > 0 and (done + failed) >= total and max_fin is not None:
            fin_dt = max_fin if max_fin.tzinfo else max_fin.replace(tzinfo=timezone.utc)
            completed_at = fin_dt.isoformat()
            if b.created_at is not None:
                crt_dt = b.created_at if b.created_at.tzinfo else b.created_at.replace(tzinfo=timezone.utc)
                duration_sec = round(max(0.0, (fin_dt - crt_dt).total_seconds()), 1)
        last_to, last_at, last_status, last_detail, last_deliv_at = last_sent_map.get(
            b.id, (None, None, None, None, None)
        )
        from app.core.retention import get_retention_policy
        pol = get_retention_policy(db)
        exp_iso = None
        kept_label = "Kept until you delete it"
        days_left = None
        exp_warn = None
        if getattr(b, "expires_at", None) is not None:
            edt = b.expires_at if b.expires_at.tzinfo else b.expires_at.replace(tzinfo=timezone.utc)
            exp_iso = edt.isoformat()
            kept_label = f"Kept until {edt.strftime('%d %b %Y, %H:%M UTC')}"
            days_left = max(0.0, round((edt - datetime.now(timezone.utc)).total_seconds() / 86400.0, 2))
            if days_left <= 1.0:
                exp_warn = 1
            elif days_left <= 7.0:
                exp_warn = 7
            elif days_left <= 14.0:
                exp_warn = 14
        result.append({
            "id": b.id,
            "name": b.name,
            "created_at": b.created_at.isoformat() if b.created_at else None,
            "completed_at": completed_at,
            "duration_sec": duration_sec,
            "file_count": total,
            "done_count": done,
            "failed_count": failed,
            "incomplete_files_count": max(0, total - done),
            "file_names": fnames,
            "last_sent_to": last_to,
            "last_sent_at": last_at,
            "last_sent_status": last_status,
            "last_sent_detail": last_detail,
            "last_delivered_at": last_deliv_at,
            "retention_days": getattr(b, "retention_days", None),
            "expires_at": exp_iso,
            "kept_label": kept_label,
            "days_until_expiry": days_left,
            "expiry_warning_days": exp_warn,
            "allow_user_extend": bool(pol.get("allow_user_extend", True)),
        })
    return result


@router.get("/batches/history")
def list_batch_history(
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Return non-PII history records for expired and manually deleted batches."""
    rows = (
        db.query(BatchHistoryModel)
        .filter(BatchHistoryModel.user_id == user.id)
        .order_by(BatchHistoryModel.deleted_at.desc())
        .all()
    )
    return [
        {
            "id": h.id,
            "batch_id": h.batch_id,
            "batch_name": h.batch_name,
            "uploaded_at": h.uploaded_at.isoformat() if h.uploaded_at else None,
            "file_count": h.file_count,
            "status_summary": h.status_summary,
            "outcome": h.outcome,
            "reason_text": h.reason_text,
            "deleted_at": h.deleted_at.isoformat() if h.deleted_at else None,
        }
        for h in rows
    ]


from collections import defaultdict as _dd_send, deque as _dq_send
_SEND_MIN_WINDOW = float(os.getenv("SEND_RATE_MIN_WINDOW_SEC", "60") or "60")
_SEND_MIN_MAX = int(os.getenv("SEND_RATE_PER_MIN_MAX", "10") or "10")
_SEND_HOUR_WINDOW = float(os.getenv("SEND_RATE_HOUR_WINDOW_SEC", "3600") or "3600")
_SEND_HOUR_MAX = int(os.getenv("SEND_RATE_PER_HOUR_MAX", "100") or "100")
_SEND_ADDR_WINDOW = float(os.getenv("SEND_RATE_ADDR_WINDOW_SEC", "600") or "600")
_SEND_ADDR_MAX = int(os.getenv("SEND_RATE_PER_ADDR_MAX", "5") or "5")
_send_user_min_hits: Dict[str, Any] = _dd_send(_dq_send)
_send_user_hour_hits: Dict[str, Any] = _dd_send(_dq_send)
_send_addr_hits: Dict[str, Any] = _dd_send(_dq_send)


class VerifyEmailRequest(BaseModel):
    email: str
    force_recheck: bool = False


class SendConfirmCodeRequest(BaseModel):
    email: str


class SendPersonalPdfRequest(BaseModel):
    email: str
    password: str
    send_anyway: bool = False
    require_confirm: bool = False
    confirm_code: Optional[str] = None


@router.post("/email/verify")
def verify_recipient_email(
    payload: VerifyEmailRequest,
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Check whether a recipient email address exists using local checks + provider-neutral API."""
    from app.core.email_verify import check_recipient_email

    res, err = check_recipient_email(
        payload.email,
        user_id=user.id,
        db=db,
        force_recheck=payload.force_recheck,
        apply_rate_limit=True,
        is_admin=(getattr(user, "role", "") == "admin"),
    )
    if err:
        code = 429 if "per minute" in err else 400
        raise HTTPException(status_code=code, detail=err)
    return res


@router.post("/batches/{batch_id}/send-confirm-code")
def send_recipient_confirmation_code(
    batch_id: str,
    payload: SendConfirmCodeRequest,
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Optional 6-digit recipient confirmation code (single use, 10-min expiry, max 5 tries, stored hashed)."""
    import secrets
    from datetime import timedelta
    from app.core.email_verify import check_recipient_email
    from app.core.personal_pdf import send_confirm_code_email

    batch = db.query(BatchModel).filter(BatchModel.id == batch_id, BatchModel.user_id == user.id).first()
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")

    res, err = check_recipient_email(payload.email, user_id=user.id, db=db, apply_rate_limit=True)
    if err:
        raise HTTPException(status_code=429 if "Too many" in err else 400, detail=err)
    if not res or not res.get("can_send"):
        raise HTTPException(status_code=400, detail=res.get("message") if res else "Invalid recipient email.")

    clean_email = res["email"]
    now_utc = datetime.now(timezone.utc)
    recent_count = (
        db.query(RecipientConfirmCodeModel)
        .filter(
            RecipientConfirmCodeModel.user_id == user.id,
            RecipientConfirmCodeModel.recipient_email == clean_email,
            RecipientConfirmCodeModel.created_at >= now_utc - timedelta(minutes=5),
        )
        .count()
    )
    if recent_count >= 3:
        raise HTTPException(status_code=429, detail="Too many confirmation code requests. Please wait a few minutes.")

    raw_code = f"{secrets.randbelow(1000000):06d}"
    code_hash = hashlib.sha256(raw_code.encode("utf-8")).hexdigest()
    rec = RecipientConfirmCodeModel(
        batch_id=batch.id,
        user_id=user.id,
        recipient_email=clean_email,
        code_hash=code_hash,
        expires_at=now_utc + timedelta(minutes=10),
    )
    db.add(rec)
    safe_commit(db)

    mail_err = send_confirm_code_email(clean_email, raw_code, batch.name)
    if mail_err:
        raise HTTPException(status_code=502, detail=mail_err)
    return {"ok": True, "recipient": clean_email, "expires_in_minutes": 10}


@router.post("/batches/{batch_id}/send-personal-pdf")
def send_batch_personal_pdf(
    batch_id: str,
    payload: SendPersonalPdfRequest,
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Build an in-memory AES-256 encrypted Personal Information PDF and email it via SMTP."""
    from app.core.email_verify import check_recipient_email
    from app.core.personal_pdf import (
        validate_send_inputs,
        build_encrypted_personal_pdf,
        send_encrypted_pdf_email,
    )

    batch = db.query(BatchModel).filter(BatchModel.id == batch_id, BatchModel.user_id == user.id).first()
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")

    clean_email, val_err = validate_send_inputs(payload.email, payload.password)
    if val_err:
        raise HTTPException(status_code=400, detail=val_err)

    # Server-side re-verification so clients cannot bypass the email existence check
    ver_res, ver_err = check_recipient_email(clean_email, user_id=user.id, db=db, apply_rate_limit=False)
    if ver_err:
        raise HTTPException(status_code=400, detail=ver_err)
    if ver_res and not ver_res.get("can_send"):
        raise HTTPException(status_code=400, detail=ver_res.get("message") or "Invalid recipient email address.")
    clean_email = ver_res["email"] if ver_res else clean_email

    # Optional recipient confirmation (6-digit code)
    require_confirm_env = os.getenv("REQUIRE_RECIPIENT_CONFIRM", "false").strip().lower() == "true"
    if payload.require_confirm or require_confirm_env:
        code_in = (payload.confirm_code or "").strip()
        if not code_in:
            raise HTTPException(status_code=400, detail="Recipient 6-digit confirmation code is required.")
        now_utc = datetime.now(timezone.utc)
        rec = (
            db.query(RecipientConfirmCodeModel)
            .filter(
                RecipientConfirmCodeModel.batch_id == batch.id,
                RecipientConfirmCodeModel.user_id == user.id,
                RecipientConfirmCodeModel.recipient_email == clean_email,
                RecipientConfirmCodeModel.used == False,
            )
            .order_by(RecipientConfirmCodeModel.created_at.desc())
            .first()
        )
        if not rec:
            raise HTTPException(status_code=400, detail="No active confirmation code found. Send a new code first.")
        exp_dt = rec.expires_at if rec.expires_at.tzinfo else rec.expires_at.replace(tzinfo=timezone.utc)
        if now_utc > exp_dt:
            raise HTTPException(status_code=400, detail="Confirmation code has expired. Request a new code.")
        if rec.attempts >= 5:
            raise HTTPException(status_code=400, detail="Maximum confirmation attempts exceeded. Request a new code.")
        in_hash = hashlib.sha256(code_in.encode("utf-8")).hexdigest()
        if not hmac.compare_digest(rec.code_hash, in_hash):
            rec.attempts += 1
            safe_commit(db)
            raise HTTPException(status_code=400, detail="Incorrect confirmation code.")
        rec.used = True
        safe_commit(db)

    now = time.monotonic()
    umin = _send_user_min_hits[user.id]
    while umin and (now - umin[0]) > _SEND_MIN_WINDOW:
        umin.popleft()
    uhr = _send_user_hour_hits[user.id]
    while uhr and (now - uhr[0]) > _SEND_HOUR_WINDOW:
        uhr.popleft()
    aq = _send_addr_hits[f"{user.id}:{clean_email.lower()}"]
    while aq and (now - aq[0]) > _SEND_ADDR_WINDOW:
        aq.popleft()

    if len(umin) >= _SEND_MIN_MAX:
        wait_sec = max(1, int(_SEND_MIN_WINDOW - (now - umin[0])))
        raise HTTPException(
            status_code=429,
            detail=f"You can send {_SEND_MIN_MAX} emails per minute. Try again in {wait_sec} seconds.",
        )
    if len(uhr) >= _SEND_HOUR_MAX:
        wait_sec = max(1, int(_SEND_HOUR_WINDOW - (now - uhr[0])))
        raise HTTPException(
            status_code=429,
            detail=f"You can send {_SEND_HOUR_MAX} emails per hour. Try again in {wait_sec} seconds.",
        )
    if len(aq) >= _SEND_ADDR_MAX:
        wait_sec = max(1, int(_SEND_ADDR_WINDOW - (now - aq[0])))
        raise HTTPException(
            status_code=429,
            detail=f"You can send {_SEND_ADDR_MAX} emails per {int(_SEND_ADDR_WINDOW // 60)} minutes to this address. Try again in {wait_sec} seconds.",
        )

    pd_data = get_batch_personal_details(batch_id=batch_id, user=user, db=db)
    personal_files = pd_data.get("files") or []
    total_items = sum(len(fl.get("items") or []) for fl in personal_files)
    if total_items == 0:
        raise HTTPException(status_code=400, detail="This batch has no personal information to send.")

    incomplete_files_count = (
        db.query(FileModel)
        .filter(FileModel.batch_id == batch.id, FileModel.stage != "Done")
        .count()
    )

    created_str = batch.created_at.strftime("%Y-%m-%d %H:%M UTC") if batch.created_at else datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    pdf_bytes, item_count = build_encrypted_personal_pdf(
        batch_name=batch.name,
        created_at_str=created_str,
        total_files=len(personal_files),
        personal_files=personal_files,
        password=payload.password,
        incomplete_files_count=incomplete_files_count,
    )

    attach_name = f"personal_info_{batch.id[:8]}.pdf"
    msg_id = f"<{uuid.uuid4()}@ecm-project.duckdns.org>"
    smtp_err = send_encrypted_pdf_email(
        recipient_email=clean_email,
        pdf_bytes=pdf_bytes,
        attachment_name=attach_name,
        batch_name=batch.name,
        created_at_str=created_str,
        message_id=msg_id,
    )
    if not smtp_err:
        umin.append(now)
        uhr.append(now)
        aq.append(now)

    delivery_status = "Failed" if smtp_err else "Accepted"
    audit = SendAuditModel(
        batch_id=batch.id,
        user_id=user.id,
        user_email=user.email,
        recipient_email=clean_email,
        item_count=item_count,
        status="failed" if smtp_err else "success",
        delivery_status=delivery_status,
        delivery_detail=smtp_err or "Accepted by mail server",
        message_id=msg_id,
        error_message=smtp_err,
    )
    db.add(audit)
    safe_commit(db)

    if smtp_err:
        raise HTTPException(status_code=502, detail=smtp_err)

    sent_at_iso = audit.created_at.isoformat() if audit.created_at else datetime.now(timezone.utc).isoformat()
    return {
        "ok": True,
        "recipient": clean_email,
        "item_count": item_count,
        "pdf_size_bytes": len(pdf_bytes),
        "sent_at": sent_at_iso,
        "audit_id": audit.id,
        "delivery_status": delivery_status,
        "message_id": msg_id,
        "incomplete_files_count": incomplete_files_count,
    }


@router.post("/webhooks/email-status")
async def email_delivery_status_webhook(
    request: Request,
    x_webhook_signature: Optional[str] = Header(None),
    x_webhook_timestamp: Optional[str] = Header(None),
    db: Session = Depends(get_db),
):
    """Signed webhook for real delivery/bounce/block/spam status updates."""
    from app.core.email_verify import mark_address_hard_bounced, verify_webhook_signature

    raw_body = await request.body()
    ok, sig_err = verify_webhook_signature(raw_body, x_webhook_signature, x_webhook_timestamp)
    if not ok:
        raise HTTPException(status_code=401, detail=sig_err)

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON payload")

    event_id = str(payload.get("event_id") or "").strip()
    event_raw = str(payload.get("event") or "").strip().lower()
    message_id = str(payload.get("message_id") or "").strip()
    recipient = str(payload.get("recipient") or "").strip().lower()
    reason = str(payload.get("reason") or "").strip()

    if not event_id or not event_raw:
        raise HTTPException(status_code=400, detail="Missing event_id or event")

    if db.query(EmailWebhookEventModel).filter(EmailWebhookEventModel.event_id == event_id).first():
        return {"ok": True, "duplicate": True}

    status_map = {
        "accepted": "Accepted",
        "delivered": "Delivered",
        "soft_bounce": "Soft bounce",
        "hard_bounce": "Hard bounce",
        "blocked": "Blocked",
        "spam_complaint": "Spam complaint",
    }
    norm_status = status_map.get(event_raw)
    if not norm_status:
        raise HTTPException(status_code=400, detail=f"Unsupported event '{event_raw}'")

    db.add(
        EmailWebhookEventModel(
            event_id=event_id,
            message_id=message_id or None,
            event_type=norm_status,
            recipient_email=recipient or None,
        )
    )

    audit = None
    if message_id:
        audit = db.query(SendAuditModel).filter(SendAuditModel.message_id == message_id).first()
    if not audit and recipient:
        audit = (
            db.query(SendAuditModel)
            .filter(SendAuditModel.recipient_email == recipient)
            .order_by(SendAuditModel.created_at.desc())
            .first()
        )
    if audit:
        audit.delivery_status = norm_status
        audit.delivery_detail = reason or norm_status
        if norm_status == "Delivered":
            audit.delivered_at = datetime.now(timezone.utc)

    if norm_status == "Hard bounce" and recipient:
        mark_address_hard_bounced(db, recipient, reason or "Hard bounce: address not found")

    safe_commit(db)
    return {"ok": True, "delivery_status": norm_status}


@router.get("/batches/{batch_id}/send-audits")
def get_batch_send_audits(
    batch_id: str,
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    batch = db.query(BatchModel).filter(BatchModel.id == batch_id, BatchModel.user_id == user.id).first()
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")
    rows = (
        db.query(SendAuditModel)
        .filter(SendAuditModel.batch_id == batch_id, SendAuditModel.user_id == user.id)
        .order_by(SendAuditModel.created_at.desc())
        .all()
    )
    return [
        {
            "id": r.id,
            "user_email": r.user_email,
            "batch_id": r.batch_id,
            "recipient_email": r.recipient_email,
            "item_count": r.item_count,
            "status": r.status,
            "error_message": r.error_message,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]


@router.get("/batches/{batch_id}")
def get_batch(
    batch_id: str,
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    batch = (
        db.query(BatchModel)
        .filter(BatchModel.id == batch_id, BatchModel.user_id == user.id)
        .first()
    )
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")

    corrections_count = (
        db.query(CorrectionModel).filter(CorrectionModel.user_id == user.id).count()
    )

    from sqlalchemy.orm import defer

    files_list = (
        db.query(FileModel)
        .options(defer(FileModel.preview_data), defer(FileModel.file_blob))
        .filter(FileModel.batch_id == batch.id)
        .all()
    )
    file_ids = [f.id for f in files_list]
    fields_by_file: Dict[str, List[Any]] = {}
    if file_ids:
        from collections import namedtuple
        _FldRow = namedtuple("_FldRow", [
            "id", "file_id", "label", "original_label", "value", "original_value",
            "confidence", "position", "source", "page", "bbox", "is_sensitive",
            "detector_tag", "is_edited", "meta_info",
        ])
        for row in db.query(
            FieldModel.id, FieldModel.file_id, FieldModel.label, FieldModel.original_label,
            FieldModel.value, FieldModel.original_value, FieldModel.confidence,
            FieldModel.position, FieldModel.source, FieldModel.page, FieldModel.bbox,
            FieldModel.is_sensitive, FieldModel.detector_tag, FieldModel.is_edited, FieldModel.meta_info,
        ).filter(FieldModel.file_id.in_(file_ids)).all():
            fields_by_file.setdefault(row[1], []).append(_FldRow(*row))
    all_overrides = (
        db.query(PersonalOverrideModel)
        .filter(PersonalOverrideModel.user_id == user.id)
        .order_by(PersonalOverrideModel.updated_at.asc())
        .all()
    )
    ov_by_file_id: Dict[str, List[PersonalOverrideModel]] = {}
    ov_by_sha: Dict[str, List[PersonalOverrideModel]] = {}
    for _ov in all_overrides:
        if _ov.file_id:
            ov_by_file_id.setdefault(_ov.file_id, []).append(_ov)
        if _ov.file_sha256:
            ov_by_sha.setdefault(_ov.file_sha256, []).append(_ov)
    from app.core.personal_details import deduplicate_personal_list, merge_personal_items_with_overrides

    total_files = len(files_list)
    done_files = sum(1 for f in files_list if f.stage == "Done")
    failed_files = sum(1 for f in files_list if f.stage == "Failed")

    # Part 5, Point 3: The percentage must equal finished files divided by total files.
    pct = round((done_files / total_files * 100)) if total_files > 0 else 0

    files_data = []
    all_latencies = []
    batch_retries = 0
    batch_429s = 0
    personal_file_count = 0

    for f in files_list:
        fields_data = []
        for fld in fields_by_file.get(f.id, []):
            meta = {}
            if getattr(fld, "meta_info", None):
                try:
                    meta = json.loads(fld.meta_info)
                except Exception:
                    meta = {}
            lbl_c = meta.get("label_confidence")
            if lbl_c is None and (not fld.label or not fld.label.strip()):
                lbl_c = None
            elif lbl_c is None:
                lbl_c = 0.90
            fields_data.append({
                "id": fld.id,
                "label": fld.label,
                "orig_label": getattr(fld, "original_label", None) or fld.label,
                "value": fld.value,
                "orig": fld.original_value,
                "conf": fld.confidence,
                "val_conf": meta.get("value_confidence", fld.confidence),
                "lbl_conf": lbl_c,
                "structure_type": meta.get("structure_type", "label_value_pair"),
                "structure_group": meta.get("structure_group", "fields"),
                "structure_confidence": meta.get("structure_confidence", 1.0),
                "region_id": meta.get("region_id"),
                "section": meta.get("section", "Overview"),
                "reading_order": meta.get("reading_order", fld.position + 1),
                "src": fld.source,
                "page": fld.page or 1,
                "bbox": json.loads(fld.bbox) if fld.bbox else None,
                "is_sensitive": bool(fld.is_sensitive),
                "detector_tag": getattr(fld, "detector_tag", None),
                "masked_value": meta.get("masked_value"),
                "is_unlabelled": not bool(fld.label and fld.label.strip()),
                "is_edited": bool(getattr(fld, "is_edited", False) or fld.source == "edited"),
                "reason": meta.get("reason", ""),
                "suggested_label": meta.get("suggested_label", ""),
                "alternatives": meta.get("alternatives", []),
                "hint": meta.get("hint", ""),
                "grounding_span": meta.get("grounding_span"),
                "split_suggestion": meta.get("split_suggestion"),
                "in_more_details": meta.get("in_more_details", False),
                "is_promoted": meta.get("is_promoted", True),
                "added_by_app": bool(meta.get("added_by_app", False)),
                "evidence": meta.get("evidence"),
                "validation_status": meta.get("validation_status"),
                "review": bool(meta.get("review", False) or (fld.confidence is not None and fld.confidence < 0.85)),
                "check_reason": meta.get("check_reason") or (
                    f"Low confidence ({round(float(fld.confidence or 0.90) * 100)}%)"
                    if (meta.get("review") or (fld.confidence is not None and fld.confidence < 0.85))
                    else None
                ),
                "ocr_alternative": meta.get("ocr_alternative"),
            })
        
        timings_dict = {}
        if f.stage_timings:
            try:
                timings_dict = json.loads(f.stage_timings)
                if "total_ms" in timings_dict and timings_dict["total_ms"] > 0:
                    all_latencies.append(timings_dict["total_ms"])
                batch_retries += timings_dict.get("retries", 0)
                batch_429s += timings_dict.get("count_429", 0)
            except Exception:
                pass

        clean_err = f.error
        if clean_err:
            cl = clean_err.lower()
            if "password" in cl:
                clean_err = "password protected file"
            elif "empty" in cl:
                clean_err = "file is empty"
            elif "damaged" in cl or "corrupt" in cl:
                clean_err = "file damaged"
            elif "ocr" in cl or "image" in cl or "text could not be read" in cl:
                clean_err = "text could not be read from the image"
            elif "reader" in cl or "unavailable" in cl or "worker" in cl:
                clean_err = "reader unavailable"

        # Status and message must agree: "Done" only when reading succeeded.
        clean_status = f.status
        clean_stage = f.stage
        if clean_status in ["Failed", "Damaged", "Empty", "Locked"]:
            if len(fields_data) > 0:
                clean_stage = "Done"
                clean_status = "Done, check"
            else:
                clean_stage = "Failed"
                clean_status = "Failed"
        elif clean_stage == "Failed":
            if len(fields_data) > 0:
                clean_stage = "Done"
                clean_status = "Done, check"
            else:
                clean_status = "Failed"
        elif clean_stage == "Done":
            if clean_status and clean_status.startswith("Incomplete"):
                pass
            else:
                clean_status = clean_status if clean_status in ["Done", "Done, check", "Needs check"] else "Done"
        else:
            if not (clean_stage and (clean_stage.startswith("Reading page") or clean_stage in ("Extracting details", "Verifying values"))):
                clean_stage = "Waiting" if clean_stage == "Waiting" else "Still reading"

        # Check reasons: never empty when check or failure is needed; no sensitive findings flags
        check_reasons = getattr(f, "check_reasons", None) or clean_err
        if check_reasons and "sensitive finding" in check_reasons.lower():
            parts = [p.strip() for p in check_reasons.split(";") if "sensitive finding" not in p.lower()]
            check_reasons = "; ".join(parts) if parts else None

        if check_reasons and ("0°" in check_reasons or "contrast normalization" in check_reasons.lower() or "readable text" in check_reasons.lower()):
            check_reasons = "No readable text found on this page. It may be blank."
        if clean_err and ("0°" in clean_err or "contrast normalization" in clean_err.lower() or "readable text" in clean_err.lower()):
            clean_err = "No readable text found on this page. It may be blank."

        if clean_status in ["Done, check", "Needs check"] and not check_reasons:
            check_reasons = "Verification required for extracted details"
        elif clean_status == "Failed" and not check_reasons:
            check_reasons = clean_err or "No readable text found on this page. It may be blank."
        elif clean_status == "Done":
            check_reasons = None

        # Grouping: Failed files must not be grouped under a normal document type.
        doc_type_val = f.doc_type
        if clean_stage == "Failed" or clean_status == "Failed" or not doc_type_val:
            doc_type_val = "Could not read"

        # Never match a file with itself or show dup of own name
        dup_val = f.duplicate_of
        if dup_val == f.original_name:
            dup_val = None

        tags_list = []
        if getattr(f, "tags", None):
            try:
                tags_list = json.loads(f.tags)
            except Exception:
                tags_list = []

        raw_text_dict = {}
        if getattr(f, "raw_text_by_page", None):
            try:
                raw_text_dict = json.loads(f.raw_text_by_page)
            except Exception:
                raw_text_dict = {}

        # Merge AI personal-information flags + persisted user overrides (survives reprocess & re-upload)
        try:
            ai_pd_items = timings_dict.get("personal_details_cache_v3")
            if not isinstance(ai_pd_items, list):
                ai_pd_items = []
            ov_rows = list(ov_by_file_id.get(f.id, []))
            if f.sha256:
                _seen_ov = {o.id for o in ov_rows}
                for _o in ov_by_sha.get(f.sha256, []):
                    if _o.id not in _seen_ov:
                        ov_rows.append(_o)
                        _seen_ov.add(_o.id)
            merged_pd, personal_keys = merge_personal_items_with_overrides(ai_pd_items, fields_data, ov_rows)
            merged_pd = deduplicate_personal_list(merged_pd)
            ov_by_key = {
                (str(o.label).strip().lower(), str(o.value).strip().lower()): o
                for o in ov_rows
            }
            for fd in fields_data:
                fk = (str(fd.get("label") or "").strip().lower(), str(fd.get("value") or "").strip().lower())
                fd["is_personal"] = fk in personal_keys
                fd["added_by_user"] = False
                ov_match = ov_by_key.get(fk)
                fd["override_id"] = ov_match.id if ov_match else None

            existing_fks = {
                (str(fd.get("label") or "").strip().lower(), str(fd.get("value") or "").strip().lower())
                for fd in fields_data
            }
            for pd_it in merged_pd:
                if pd_it.get("added_by_user"):
                    pk = (str(pd_it["label"]).strip().lower(), str(pd_it["value"]).strip().lower())
                    if pk not in existing_fks:
                        fields_data.append({
                            "id": f"user_{pd_it['override_id']}",
                            "label": pd_it["label"],
                            "orig_label": pd_it["label"],
                            "value": pd_it["value"],
                            "orig": pd_it["value"],
                            "conf": 1.0,
                            "val_conf": 1.0,
                            "lbl_conf": 1.0,
                            "structure_type": "label_value_pair",
                            "structure_group": "fields",
                            "structure_confidence": 1.0,
                            "region_id": None,
                            "section": "Personal Details",
                            "reading_order": len(fields_data) + 1,
                            "src": "user",
                            "page": 1,
                            "bbox": None,
                            "is_sensitive": bool(pd_it.get("is_sensitive", False)),
                            "detector_tag": None,
                            "masked_value": pd_it.get("masked_value"),
                            "is_unlabelled": False,
                            "is_edited": False,
                            "reason": "",
                            "suggested_label": "",
                            "alternatives": [],
                            "hint": "",
                            "grounding_span": None,
                            "split_suggestion": None,
                            "in_more_details": False,
                            "is_promoted": True,
                            "is_personal": True,
                            "added_by_user": True,
                            "override_id": pd_it["override_id"],
                        })
            personal_count = len(merged_pd)
            if len(merged_pd) > 0:
                personal_file_count += 1
        except Exception as _pde:
            logger.debug(f"Personal merge in get_batch skipped: {_pde}")
            personal_count = 0

        taking_longer = bool(
            clean_stage not in ("Done", "Failed")
            and getattr(f, "started_at", None)
            and (datetime.now(timezone.utc) - (f.started_at if f.started_at.tzinfo else f.started_at.replace(tzinfo=timezone.utc))).total_seconds() > 45
        )
        files_data.append({
            "id": f.id,
            "name": f.original_name,
            "relative_path": f.relative_path or f.original_name,
            "page_count": f.page_count or len(raw_text_dict) or 1,
            "personal_count": personal_count,
            "failed_pages": timings_dict.get("failed_pages", []),
            "remaining_pages": timings_dict.get("remaining_pages", []),
            "page_limit_notice": timings_dict.get("page_limit_notice"),
            "page_read_info": timings_dict.get("page_read_info", []),
            "taking_longer": taking_longer,
            "type": doc_type_val,
            "type_confidence": timings_dict.get("type_confidence", 0.95),
            "top_candidates": timings_dict.get("top_candidates", [{"type": doc_type_val, "score": 0.95}]),
            "best_guess": timings_dict.get("best_guess", {"type": doc_type_val, "score": 0.95}),
            "second_guess": timings_dict.get("second_guess", None),
            "type_explanation": timings_dict.get("type_explanation", f"Classified as {doc_type_val}"),
            "cond": f.page_condition or "clean",
            "dup": dup_val,
            "status": clean_status,
            "stage": clean_stage,
            "error": clean_err,
            "check_reasons": check_reasons,
            "document_summary": getattr(f, "document_summary", None),
            "tags": tags_list,
            "raw_text_by_page": raw_text_dict,
            "pipeline_version": getattr(f, "pipeline_version", "2.3.0"),
            "registry_version": getattr(f, "registry_version", "2.3.0"),
            "provider": f.provider_name or timings_dict.get("provider", "local_ocr"),
            "ocr_provider": timings_dict.get("ocr_provider") or f.provider_name or "local_ocr",
            "model": f.model_name or timings_dict.get("model", "default"),
            "is_fallback": f.is_fallback or timings_dict.get("is_fallback", False),
            "fallback_triggered": bool(timings_dict.get("fallback_triggered") or f.is_fallback),
            "timings": {k: v for k, v in timings_dict.items() if k != "personal_details_cache_v3"},
            "fields": fields_data,
            "tables": json.loads(f.tables_data) if getattr(f, "tables_data", None) else [],
            "regions": json.loads(f.regions_data) if getattr(f, "regions_data", None) else [],
        })

    # Summary calculations (p50, p95, total time, 429s, retries, failures)
    p50_ms = 0.0
    p95_ms = 0.0
    if all_latencies:
        all_latencies.sort()
        n = len(all_latencies)
        p50_idx = int(0.50 * (n - 1))
        p95_idx = int(0.95 * (n - 1))
        p50_ms = round(all_latencies[p50_idx], 2)
        p95_ms = round(all_latencies[p95_idx], 2)

    total_batch_time_ms = 0.0
    if batch.created_at:
        finished_times = [f.finished_at for f in files_list if f.finished_at]
        if finished_times:
            latest_finish = max(finished_times)
            b_created = batch.created_at if batch.created_at.tzinfo else batch.created_at.replace(tzinfo=timezone.utc)
            l_finish = latest_finish if latest_finish.tzinfo else latest_finish.replace(tzinfo=timezone.utc)
            total_batch_time_ms = max(0.0, round((l_finish - b_created).total_seconds() * 1000, 2))
        else:
            total_batch_time_ms = sum(all_latencies)

    batch_summary = {
        "total_time_ms": total_batch_time_ms,
        "p50_ms": p50_ms,
        "p95_ms": p95_ms,
        "count_429": batch_429s,
        "retries": batch_retries,
        "failures": failed_files,
        "files_processed": len(all_latencies),
    }

    from app.core.retention import get_retention_policy
    pol = get_retention_policy(db)
    exp_iso = None
    kept_label = "Kept until you delete it"
    days_left = None
    if getattr(batch, "expires_at", None) is not None:
        edt = batch.expires_at if batch.expires_at.tzinfo else batch.expires_at.replace(tzinfo=timezone.utc)
        exp_iso = edt.isoformat()
        kept_label = f"Kept until {edt.strftime('%d %b %Y, %H:%M UTC')}"
        days_left = max(0.0, round((edt - datetime.now(timezone.utc)).total_seconds() / 86400.0, 2))

    return {
        "id": batch.id,
        "name": batch.name,
        "created_at": batch.created_at.isoformat() if batch.created_at else None,
        "file_count": total_files,
        "done_count": done_files,
        "failed_count": failed_files,
        "progress_pct": pct,
        "corrections_count": corrections_count,
        "personal_file_count": personal_file_count,
        "retention_days": getattr(batch, "retention_days", None),
        "expires_at": exp_iso,
        "kept_label": kept_label,
        "days_until_expiry": days_left,
        "allow_user_extend": bool(pol.get("allow_user_extend", True)),
        "summary": batch_summary,
        "files": files_data,
    }


@router.get("/batches/{batch_id}/files")
def get_batch_files_list(
    batch_id: str,
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    batch_data = get_batch(batch_id, user, db)
    return batch_data["files"]


@router.get("/batches/{batch_id}/personal-details")
def get_batch_personal_details(
    batch_id: str,
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Return document-agnostic personal details for every file in the signed-in user's batch, cached per file."""
    batch = db.query(BatchModel).filter(BatchModel.id == batch_id, BatchModel.user_id == user.id).first()
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")

    from app.core.personal_details import deduplicate_personal_list, extract_all_fields_single_pass, merge_personal_items_with_overrides

    grouped_files = []
    cache_updated = False

    from sqlalchemy.orm import defer
    files = (
        db.query(FileModel)
        .options(
            defer(FileModel.preview_data),
            defer(FileModel.file_blob),
            defer(FileModel.regions_data),
            defer(FileModel.tables_data),
        )
        .filter(FileModel.batch_id == batch.id)
        .all()
    )
    file_ids = [f.id for f in files]
    from collections import namedtuple
    _PdfFld = namedtuple("_PdfFld", ["id", "file_id", "label", "value", "page", "confidence", "is_sensitive", "meta_info"])
    fields_by_file: Dict[str, List[Any]] = {}
    if file_ids:
        for row in db.query(
            FieldModel.id, FieldModel.file_id, FieldModel.label, FieldModel.value,
            FieldModel.page, FieldModel.confidence, FieldModel.is_sensitive, FieldModel.meta_info,
        ).filter(FieldModel.file_id.in_(file_ids)).all():
            fields_by_file.setdefault(row[1], []).append(_PdfFld(*row))

    all_overrides = (
        db.query(PersonalOverrideModel)
        .filter(PersonalOverrideModel.user_id == user.id)
        .order_by(PersonalOverrideModel.updated_at.asc())
        .all()
    )
    ov_by_file_id: Dict[str, List[PersonalOverrideModel]] = {}
    ov_by_sha: Dict[str, List[PersonalOverrideModel]] = {}
    for _ov in all_overrides:
        if _ov.file_id:
            ov_by_file_id.setdefault(_ov.file_id, []).append(_ov)
        if _ov.file_sha256:
            ov_by_sha.setdefault(_ov.file_sha256, []).append(_ov)

    for f in files:
        try:
            timings_dict = json.loads(f.stage_timings) if f.stage_timings else {}
        except Exception:
            timings_dict = {}

        file_fields = fields_by_file.get(f.id, [])
        fields_list = [
            {
                "label": fld.label,
                "value": fld.value,
                "page": fld.page or 1,
                "confidence": float(fld.confidence or 0.90),
            }
            for fld in file_fields
        ]

        cached = timings_dict.get("personal_details_cache_v3")
        if isinstance(cached, list):
            ai_items = cached
        else:
            # Fast non-blocking path: read personal flags from already-extracted FieldModel rows + PII regex on raw text
            ai_items = []
            for fld in file_fields:
                try:
                    _m = json.loads(fld.meta_info) if fld.meta_info else {}
                except Exception:
                    _m = {}
                if _m.get("is_personal") or fld.is_sensitive:
                    ai_items.append({
                        "label": fld.label,
                        "type": fld.label,
                        "value": fld.value,
                        "masked_value": _m.get("masked_value") or fld.value,
                        "is_sensitive": bool(fld.is_sensitive),
                        "is_personal": True,
                        "personal_category": _m.get("personal_category") or "Identity",
                        "person_group": _m.get("person_group"),
                        "page": fld.page or 1,
                        "confidence": float(fld.confidence or 0.90),
                        "review": bool(_m.get("review", False)),
                        "check_reason": _m.get("check_reason"),
                    })

            pages_text: Dict[int, str] = {}
            if not ai_items and f.raw_text_by_page:
                try:
                    raw_parsed = json.loads(f.raw_text_by_page)
                    if isinstance(raw_parsed, dict):
                        pages_text = {int(k): str(v) for k, v in raw_parsed.items()}
                except Exception:
                    pages_text = {1: str(f.raw_text_by_page)}
                if pages_text:
                    from app.core.extraction.pii_extractor import get_pii_extractor
                    _fb_text = "\n".join(str(v) for _, v in sorted(pages_text.items()))
                    ai_items = get_pii_extractor().extract_and_enrich(
                        [],
                        _fb_text,
                        None,
                        str(f.id),
                        pages_text=pages_text,
                    ).get("personal_fields", [])

            if f.stage in ("Done", "Failed"):
                timings_dict["personal_details_cache_v3"] = ai_items
                db.query(FileModel).filter(FileModel.id == f.id).update(
                    {"stage_timings": json.dumps(timings_dict)},
                    synchronize_session=False,
                )
                cache_updated = True

        ov_rows = list(ov_by_file_id.get(f.id, []))
        if f.sha256:
            _seen_ov = {o.id for o in ov_rows}
            for _o in ov_by_sha.get(f.sha256, []):
                if _o.id not in _seen_ov:
                    ov_rows.append(_o)
                    _seen_ov.add(_o.id)
        items, _ = merge_personal_items_with_overrides(ai_items, fields_list, ov_rows)
        items = deduplicate_personal_list(items)

        grouped_files.append({
            "file_id": f.id,
            "file_name": f.original_name,
            "doc_type": f.doc_type or "Unknown",
            "ocr_provider": timings_dict.get("ocr_provider") or f.provider_name or "local_ocr",
            "fallback_triggered": bool(timings_dict.get("fallback_triggered") or f.is_fallback),
            "items": items,
            "none_found": len(items) == 0,
        })

    if cache_updated:
        with _sqlite_write_lock:
            safe_commit(db)

    from app.core.extraction.entity_relationships import associate_entities_across_batch

    person_profiles = associate_entities_across_batch(grouped_files)
    files_with_personal_count = sum(1 for fl in grouped_files if not fl["none_found"])
    logger.info(f"Served personal-details for batch {batch_id} ({len(grouped_files)} files, {len(person_profiles)} profiles)")
    return {
        "batch_id": batch.id,
        "files_with_personal_count": files_with_personal_count,
        "files": grouped_files,
        "person_profiles": person_profiles,
    }


class RenameCategoryRequest(BaseModel):
    category_id: str
    new_name: str
    new_description: Optional[str] = None


class MergeCategoryRequest(BaseModel):
    source_category_id: str
    target_category_id: str


class SplitCategoryRequest(BaseModel):
    category_id: str
    file_ids: List[str]
    new_name: str


@router.get("/batches/{batch_id}/categories")
def get_batch_categories(
    batch_id: str,
    force_recompute: bool = False,
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    batch = db.query(BatchModel).filter(BatchModel.id == batch_id, BatchModel.user_id == user.id).first()
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")

    from app.core.clustering.category_discovery import discover_batch_categories

    from sqlalchemy.orm import defer

    files_list = (
        db.query(FileModel)
        .options(defer(FileModel.preview_data), defer(FileModel.file_blob))
        .filter(FileModel.batch_id == batch.id)
        .all()
    )
    file_ids = [f.id for f in files_list]
    fields_by_file: Dict[str, List[Any]] = {}
    if file_ids:
        from collections import namedtuple
        _FldRow = namedtuple("_FldRow", [
            "id", "file_id", "label", "original_label", "value", "original_value",
            "confidence", "position", "source", "page", "bbox", "is_sensitive",
            "detector_tag", "is_edited", "meta_info",
        ])
        for row in db.query(
            FieldModel.id, FieldModel.file_id, FieldModel.label, FieldModel.original_label,
            FieldModel.value, FieldModel.original_value, FieldModel.confidence,
            FieldModel.position, FieldModel.source, FieldModel.page, FieldModel.bbox,
            FieldModel.is_sensitive, FieldModel.detector_tag, FieldModel.is_edited, FieldModel.meta_info,
        ).filter(FieldModel.file_id.in_(file_ids)).all():
            fields_by_file.setdefault(row[1], []).append(_FldRow(*row))
    all_overrides = (
        db.query(PersonalOverrideModel)
        .filter(PersonalOverrideModel.user_id == user.id)
        .order_by(PersonalOverrideModel.updated_at.asc())
        .all()
    )
    ov_by_file_id: Dict[str, List[PersonalOverrideModel]] = {}
    ov_by_sha: Dict[str, List[PersonalOverrideModel]] = {}
    for _ov in all_overrides:
        if _ov.file_id:
            ov_by_file_id.setdefault(_ov.file_id, []).append(_ov)
        if _ov.file_sha256:
            ov_by_sha.setdefault(_ov.file_sha256, []).append(_ov)
    from app.core.personal_details import deduplicate_personal_list, merge_personal_items_with_overrides

    docs_payload = []
    for f in files_list:
        try:
            timings_dict = json.loads(f.stage_timings) if f.stage_timings else {}
        except Exception:
            timings_dict = {}
        try:
            raw_text = json.loads(f.raw_text_by_page) if getattr(f, "raw_text_by_page", None) else {}
        except Exception:
            raw_text = {}
        docs_payload.append({
            "id": f.id,
            "name": f.original_name,
            "type": f.doc_type or "Unknown",
            "type_confidence": timings_dict.get("type_confidence", 0.5),
            "status": f.status,
            "document_summary": getattr(f, "document_summary", None),
            "raw_text_by_page": raw_text,
            "fields": [{"label": fld.label, "value": fld.value} for fld in fields_by_file.get(f.id, [])],
        })
    return discover_batch_categories(batch_id, docs_payload, force_recompute=force_recompute)


@router.post("/batches/{batch_id}/categories/rename")
def rename_batch_category(
    batch_id: str,
    payload: RenameCategoryRequest,
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    batch = db.query(BatchModel).filter(BatchModel.id == batch_id, BatchModel.user_id == user.id).first()
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")
    from app.core.clustering.category_discovery import rename_category

    try:
        return rename_category(batch_id, payload.category_id, payload.new_name, payload.new_description)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/batches/{batch_id}/categories/merge")
def merge_batch_categories(
    batch_id: str,
    payload: MergeCategoryRequest,
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    batch = db.query(BatchModel).filter(BatchModel.id == batch_id, BatchModel.user_id == user.id).first()
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")
    from app.core.clustering.category_discovery import merge_categories

    try:
        return merge_categories(batch_id, payload.source_category_id, payload.target_category_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/batches/{batch_id}/categories/split")
def split_batch_category(
    batch_id: str,
    payload: SplitCategoryRequest,
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    batch = db.query(BatchModel).filter(BatchModel.id == batch_id, BatchModel.user_id == user.id).first()
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")
    from app.core.clustering.category_discovery import split_category

    try:
        return split_category(batch_id, payload.category_id, payload.file_ids, payload.new_name)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


class MarkPersonalRequest(BaseModel):
    label: str
    value: str
    is_personal: bool
    category: str = "Other"


class AddPersonalRequest(BaseModel):
    label: str
    value: str
    category: str = "Other"


def _get_owned_file(db: Session, file_id: str, user_id: str) -> FileModel:
    f = (
        db.query(FileModel)
        .join(BatchModel, BatchModel.id == FileModel.batch_id)
        .filter(FileModel.id == file_id, BatchModel.user_id == user_id)
        .first()
    )
    if not f:
        raise HTTPException(status_code=404, detail="File not found")
    return f


def _log_personal_correction(
    db: Session,
    user_id: str,
    f: FileModel,
    label: str,
    value: str,
    action: str,
) -> None:
    db.add(
        PersonalCorrectionLogModel(
            user_id=user_id,
            file_id=f.id,
            file_name=f.original_name,
            file_sha256=f.sha256,
            label=label,
            value=value,
            action=action,
        )
    )


@router.post("/files/{file_id}/personal-details/mark")
def mark_personal_detail(
    file_id: str,
    req: MarkPersonalRequest,
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Mark an extracted field as personal or remove it from personal details."""
    f = _get_owned_file(db, file_id, user.id)
    lbl = req.label.strip()
    val = req.value.strip()
    if not lbl or not val:
        raise HTTPException(status_code=400, detail="Label and value are required")

    target_action = "mark_personal" if req.is_personal else "unmark_personal"
    existing = (
        db.query(PersonalOverrideModel)
        .filter(
            PersonalOverrideModel.user_id == user.id,
            or_(
                PersonalOverrideModel.file_id == f.id,
                PersonalOverrideModel.file_sha256 == f.sha256,
            ),
        )
        .all()
    )
    lk, vk = lbl.lower(), val.lower()
    matched = [
        o for o in existing
        if str(o.label).strip().lower() == lk and str(o.value).strip().lower() == vk
    ]

    if matched:
        ov = matched[0]
        if ov.action == "add" and not req.is_personal:
            # Removing a user-added item from personal removes that add override or marks unmark
            db.delete(ov)
        else:
            ov.action = target_action
            ov.file_id = f.id
    else:
        db.add(
            PersonalOverrideModel(
                user_id=user.id,
                file_id=f.id,
                file_sha256=f.sha256,
                label=lbl,
                value=val,
                action=target_action,
                category=req.category or "Other",
            )
        )

    _log_personal_correction(
        db,
        user.id,
        f,
        lbl,
        val,
        "mark_personal" if req.is_personal else "remove_personal",
    )
    with _sqlite_write_lock:
        safe_commit(db)
    return {"ok": True, "is_personal": req.is_personal}


@router.post("/files/{file_id}/personal-details/add")
def add_personal_detail(
    file_id: str,
    req: AddPersonalRequest,
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Add a missed personal detail to a file (deduplicates if label+value already exists)."""
    f = _get_owned_file(db, file_id, user.id)
    lbl = req.label.strip()
    val = req.value.strip()
    if not lbl or not val:
        raise HTTPException(status_code=400, detail="Label and value are required")

    lk, vk = lbl.lower(), val.lower()

    # Check if (label, value) already exists in extracted fields or AI personal items
    file_fields = db.query(FieldModel).filter(FieldModel.file_id == f.id).all()
    exists_in_fields = any(
        str(fld.label).strip().lower() == lk and str(fld.value).strip().lower() == vk
        for fld in file_fields
    )
    try:
        timings_dict = json.loads(f.stage_timings) if f.stage_timings else {}
    except Exception:
        timings_dict = {}
    ai_items = timings_dict.get("personal_details_cache_v3") or []
    exists_in_ai = any(
        str(it.get("label") or it.get("type") or "").strip().lower() == lk
        and str(it.get("value") or "").strip().lower() == vk
        for it in ai_items
    )

    existing_ovs = (
        db.query(PersonalOverrideModel)
        .filter(
            PersonalOverrideModel.user_id == user.id,
            or_(
                PersonalOverrideModel.file_id == f.id,
                PersonalOverrideModel.file_sha256 == f.sha256,
            ),
        )
        .all()
    )
    matched_ov = next(
        (
            o for o in existing_ovs
            if str(o.label).strip().lower() == lk and str(o.value).strip().lower() == vk
        ),
        None,
    )

    if exists_in_fields or exists_in_ai or matched_ov is not None:
        # Do not create a duplicate — mark existing one as personal instead
        if matched_ov is not None:
            if matched_ov.action == "unmark_personal":
                matched_ov.action = "mark_personal"
            matched_ov.file_id = f.id
            ov_id = matched_ov.id
        else:
            ov = PersonalOverrideModel(
                user_id=user.id,
                file_id=f.id,
                file_sha256=f.sha256,
                label=lbl,
                value=val,
                action="mark_personal",
                category=req.category or "Other",
            )
            db.add(ov)
            db.flush()
            ov_id = ov.id
        _log_personal_correction(db, user.id, f, lbl, val, "mark_personal")
        with _sqlite_write_lock:
            safe_commit(db)
        return {"ok": True, "deduplicated": True, "override_id": ov_id}

    ov = PersonalOverrideModel(
        user_id=user.id,
        file_id=f.id,
        file_sha256=f.sha256,
        label=lbl,
        value=val,
        action="add",
        category=req.category or "Other",
    )
    db.add(ov)
    db.flush()
    _log_personal_correction(db, user.id, f, lbl, val, "add")
    with _sqlite_write_lock:
        safe_commit(db)
    return {"ok": True, "deduplicated": False, "override_id": ov.id}


@router.post("/files/{file_id}/retry-pages")
def retry_failed_pages(
    file_id: str,
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Retry only failed pages for an Incomplete multi-page file and merge results."""
    f = _get_owned_file(db, file_id, user.id)
    try:
        timings_dict = json.loads(f.stage_timings) if f.stage_timings else {}
    except Exception:
        timings_dict = {}

    failed_pages = list(timings_dict.get("failed_pages") or [])
    if not failed_pages:
        return {"ok": True, "retried_pages": [], "failed_pages": []}

    from app.core.personal_details import extract_all_fields_single_pass, verify_personal_values_against_image

    pages_text: Dict[int, str] = {}
    if f.raw_text_by_page:
        try:
            raw_parsed = json.loads(f.raw_text_by_page)
            if isinstance(raw_parsed, dict):
                pages_text = {int(k): str(v) for k, v in raw_parsed.items()}
        except Exception:
            pass

    sp_res = extract_all_fields_single_pass(pages_text, f.stored_path or "", page_nums=failed_pages)
    new_fields_dicts = sp_res.get("fields") or []
    if new_fields_dicts:
        new_fields_dicts = verify_personal_values_against_image(new_fields_dicts, f.stored_path or "", f.page_condition or "")

    existing_count = db.query(FieldModel).filter(FieldModel.file_id == f.id).count()
    added_models = []
    for idx, d in enumerate(new_fields_dicts):
        meta_dict = {
            "section": d.get("section", "Overview"),
            "masked_value": d.get("masked_value"),
            "is_personal": bool(d.get("is_personal", False)),
            "personal_category": d.get("personal_category"),
            "person_group": d.get("person_group"),
            "review": bool(d.get("review", False)),
            "ocr_alternative": d.get("ocr_alternative"),
        }
        added_models.append(FieldModel(
            file_id=f.id,
            label=d["label"],
            original_label=d["label"],
            value=d["value"],
            original_value=d["value"],
            confidence=float(d.get("confidence", 0.9)),
            source="document",
            position=existing_count + idx,
            page=int(d.get("page", 1)),
            is_sensitive=bool(d.get("is_sensitive", False)),
            meta_info=json.dumps(meta_dict),
        ))

    still_failed = list(sp_res.get("failed_pages") or [])
    timings_dict["failed_pages"] = still_failed
    # Refresh personal_details_cache_v3
    pd_cache = list(timings_dict.get("personal_details_cache_v3") or [])
    pd_cache.extend([d for d in new_fields_dicts if d.get("is_personal")])
    timings_dict["personal_details_cache_v3"] = pd_cache

    with _sqlite_write_lock:
        if added_models:
            db.add_all(added_models)
        f.stage_timings = json.dumps(timings_dict)
        if still_failed:
            f.status = f"Incomplete: pages {', '.join(map(str, still_failed))} failed"
        else:
            f.status = "Done"
            f.check_reasons = timings_dict.get("page_limit_notice")
        safe_commit(db)

    return {"ok": True, "retried_pages": failed_pages, "failed_pages": still_failed}


@router.post("/files/{file_id}/read-remaining")
def read_remaining_pages(
    file_id: str,
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Read remaining pages beyond the initial MAX_PAGES_PER_RUN limit."""
    f = _get_owned_file(db, file_id, user.id)
    try:
        timings_dict = json.loads(f.stage_timings) if f.stage_timings else {}
    except Exception:
        timings_dict = {}

    rem_pages = list(timings_dict.get("remaining_pages") or [])
    if not rem_pages:
        return {"ok": True, "processed_pages": [], "remaining_pages": []}

    from app.core.personal_details import MULTIPAGE_LIMITS, extract_all_fields_single_pass, verify_personal_values_against_image

    max_p = MULTIPAGE_LIMITS["MAX_PAGES_PER_RUN"]
    batch_pages = rem_pages[:max_p]
    leftover_pages = rem_pages[max_p:]

    pages_text: Dict[int, str] = {}
    if f.raw_text_by_page:
        try:
            raw_parsed = json.loads(f.raw_text_by_page)
            if isinstance(raw_parsed, dict):
                pages_text = {int(k): str(v) for k, v in raw_parsed.items()}
        except Exception:
            pass

    sp_res = extract_all_fields_single_pass(pages_text, f.stored_path or "", page_nums=batch_pages)
    new_fields_dicts = sp_res.get("fields") or []
    if new_fields_dicts:
        new_fields_dicts = verify_personal_values_against_image(new_fields_dicts, f.stored_path or "", f.page_condition or "")

    existing_count = db.query(FieldModel).filter(FieldModel.file_id == f.id).count()
    added_models = []
    for idx, d in enumerate(new_fields_dicts):
        meta_dict = {
            "section": d.get("section", "Overview"),
            "masked_value": d.get("masked_value"),
            "is_personal": bool(d.get("is_personal", False)),
            "personal_category": d.get("personal_category"),
            "person_group": d.get("person_group"),
            "review": bool(d.get("review", False)),
            "ocr_alternative": d.get("ocr_alternative"),
        }
        added_models.append(FieldModel(
            file_id=f.id,
            label=d["label"],
            original_label=d["label"],
            value=d["value"],
            original_value=d["value"],
            confidence=float(d.get("confidence", 0.9)),
            source="document",
            position=existing_count + idx,
            page=int(d.get("page", 1)),
            is_sensitive=bool(d.get("is_sensitive", False)),
            meta_info=json.dumps(meta_dict),
        ))

    timings_dict["remaining_pages"] = leftover_pages
    if leftover_pages:
        done_so_far = (f.page_count or 1) - len(leftover_pages)
        timings_dict["page_limit_notice"] = f"Read {done_so_far} of {f.page_count} pages, limit reached"
    else:
        timings_dict["page_limit_notice"] = None

    pd_cache = list(timings_dict.get("personal_details_cache_v3") or [])
    pd_cache.extend([d for d in new_fields_dicts if d.get("is_personal")])
    timings_dict["personal_details_cache_v3"] = pd_cache

    with _sqlite_write_lock:
        if added_models:
            db.add_all(added_models)
        f.stage_timings = json.dumps(timings_dict)
        f.check_reasons = timings_dict.get("page_limit_notice")
        safe_commit(db)

    return {"ok": True, "processed_pages": batch_pages, "remaining_pages": leftover_pages}


@router.put("/files/{file_id}/personal-details/{override_id}")
def edit_added_personal_detail(
    file_id: str,
    override_id: str,
    req: AddPersonalRequest,
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Edit a user-added personal detail."""
    f = _get_owned_file(db, file_id, user.id)
    ov = (
        db.query(PersonalOverrideModel)
        .filter(
            PersonalOverrideModel.id == override_id,
            PersonalOverrideModel.user_id == user.id,
            PersonalOverrideModel.action == "add",
        )
        .first()
    )
    if not ov:
        raise HTTPException(status_code=404, detail="Added personal detail not found")

    lbl = req.label.strip()
    val = req.value.strip()
    if not lbl or not val:
        raise HTTPException(status_code=400, detail="Label and value are required")

    ov.label = lbl
    ov.value = val
    ov.file_id = f.id
    _log_personal_correction(db, user.id, f, lbl, val, "edit")
    with _sqlite_write_lock:
        safe_commit(db)
    return {"ok": True, "override_id": ov.id}


@router.delete("/files/{file_id}/personal-details/{override_id}")
def delete_added_personal_detail(
    file_id: str,
    override_id: str,
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Delete a user-added personal detail."""
    f = _get_owned_file(db, file_id, user.id)
    ov = (
        db.query(PersonalOverrideModel)
        .filter(
            PersonalOverrideModel.id == override_id,
            PersonalOverrideModel.user_id == user.id,
            PersonalOverrideModel.action == "add",
        )
        .first()
    )
    if not ov:
        raise HTTPException(status_code=404, detail="Added personal detail not found")

    lbl, val = ov.label, ov.value
    db.delete(ov)
    _log_personal_correction(db, user.id, f, lbl, val, "delete")
    with _sqlite_write_lock:
        safe_commit(db)
    return {"ok": True}


@router.get("/personal-corrections/export")
def export_personal_corrections(
    format: str = Query("json"),
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Export personal-information correction logs (file, label, value, action, timestamp)."""
    logs = (
        db.query(PersonalCorrectionLogModel)
        .filter(PersonalCorrectionLogModel.user_id == user.id)
        .order_by(PersonalCorrectionLogModel.created_at.desc())
        .all()
    )
    rows = [
        {
            "file": lg.file_name,
            "file_id": lg.file_id,
            "label": lg.label,
            "value": lg.value,
            "action": lg.action,
            "timestamp": lg.created_at.isoformat() if lg.created_at else None,
        }
        for lg in logs
    ]
    if format.lower() == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["file", "label", "value", "action", "timestamp"])
        for r in rows:
            writer.writerow([r["file"], r["label"], r["value"], r["action"], r["timestamp"] or ""])
        return Response(
            content=buf.getvalue(),
            media_type="text/csv",
            headers={"Content-Disposition": "attachment; filename=personal_corrections.csv"},
        )
    return {"corrections": rows}


@router.get("/files/{file_id}")
def get_file(
    file_id: str,
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    f = (
        db.query(FileModel)
        .join(BatchModel, BatchModel.id == FileModel.batch_id)
        .filter(FileModel.id == file_id, BatchModel.user_id == user.id)
        .first()
    )
    if not f:
        raise HTTPException(status_code=404, detail="File not found")

    fields_data = []
    for fld in f.fields:
        meta = {}
        if getattr(fld, "meta_info", None):
            try:
                meta = json.loads(fld.meta_info)
            except Exception:
                meta = {}
        lbl_c = meta.get("label_confidence")
        if lbl_c is None and (not fld.label or not fld.label.strip()):
            lbl_c = None
        elif lbl_c is None:
            lbl_c = 0.90
        fields_data.append({
            "id": fld.id,
            "label": fld.label,
            "orig_label": getattr(fld, "original_label", None) or fld.label,
            "value": fld.value,
            "orig": fld.original_value,
            "conf": fld.confidence,
            "val_conf": meta.get("value_confidence", fld.confidence),
            "lbl_conf": lbl_c,
            "structure_type": meta.get("structure_type", "label_value_pair"),
            "structure_group": meta.get("structure_group", "fields"),
            "structure_confidence": meta.get("structure_confidence", 1.0),
            "region_id": meta.get("region_id"),
            "src": fld.source,
            "page": fld.page or 1,
            "bbox": json.loads(fld.bbox) if fld.bbox else None,
            "is_sensitive": bool(fld.is_sensitive),
            "detector_tag": getattr(fld, "detector_tag", None),
            "is_unlabelled": not bool(fld.label and fld.label.strip()),
            "is_edited": bool(getattr(fld, "is_edited", False) or fld.source == "edited"),
            "reason": meta.get("reason", ""),
            "suggested_label": meta.get("suggested_label", ""),
            "alternatives": meta.get("alternatives", []),
            "hint": meta.get("hint", ""),
            "grounding_span": meta.get("grounding_span"),
            "split_suggestion": meta.get("split_suggestion"),
            "in_more_details": meta.get("in_more_details", False),
            "is_promoted": meta.get("is_promoted", True),
        })

    clean_stage = f.stage
    clean_status = f.status
    if clean_status in ["Failed", "Damaged", "Empty", "Locked"]:
        clean_stage = "Failed"
        clean_status = "Failed"
    elif clean_stage == "Failed":
        clean_status = "Failed"
    elif clean_stage == "Done":
        clean_status = clean_status if clean_status in ["Done", "Done, check", "Needs check"] else "Done"
    else:
        clean_stage = "Waiting" if clean_stage == "Waiting" else "Still reading"

    check_reasons = getattr(f, "check_reasons", None) or f.error
    if check_reasons and "sensitive finding" in check_reasons.lower():
        parts = [p.strip() for p in check_reasons.split(";") if "sensitive finding" not in p.lower()]
        check_reasons = "; ".join(parts) if parts else None

    if check_reasons and ("0°" in check_reasons or "contrast normalization" in check_reasons.lower() or "readable text" in check_reasons.lower()):
        check_reasons = "No readable text found on this page. It may be blank."

    err_clean = f.error
    if err_clean and ("0°" in err_clean or "contrast normalization" in err_clean.lower() or "readable text" in err_clean.lower()):
        err_clean = "No readable text found on this page. It may be blank."

    if clean_status in ["Done, check", "Needs check"] and not check_reasons:
        check_reasons = "Verification required for extracted details"
    elif clean_status == "Failed" and not check_reasons:
        check_reasons = err_clean or "No readable text found on this page. It may be blank."
    elif clean_status == "Done":
        check_reasons = None

    doc_type_val = f.doc_type
    if clean_stage == "Failed" or clean_status == "Failed" or not doc_type_val:
        doc_type_val = "Could not read"

    dup_val = f.duplicate_of
    if dup_val == f.original_name:
        dup_val = None

    timings_dict = {}
    if getattr(f, "stage_timings", None):
        try:
            timings_dict = json.loads(f.stage_timings)
        except Exception:
            timings_dict = {}

    return {
        "id": f.id,
        "batch_id": f.batch_id,
        "name": f.original_name,
        "relative_path": f.relative_path or f.original_name,
        "type": doc_type_val,
        "type_confidence": timings_dict.get("type_confidence", 0.95),
        "top_candidates": timings_dict.get("top_candidates", [{"type": doc_type_val, "score": 0.95}]),
        "best_guess": timings_dict.get("best_guess", {"type": doc_type_val, "score": 0.95}),
        "second_guess": timings_dict.get("second_guess", None),
        "type_explanation": timings_dict.get("type_explanation", f"Classified as {doc_type_val}"),
        "cond": f.page_condition or "clean",
        "dup": dup_val,
        "status": clean_status,
        "stage": clean_stage,
        "error": f.error,
        "check_reasons": check_reasons,
        "fields": fields_data,
        "tables": json.loads(f.tables_data) if getattr(f, "tables_data", None) else [],
        "regions": json.loads(f.regions_data) if getattr(f, "regions_data", None) else [],
    }


@router.get("/admin/workers/health")
@router.get("/health/workers")
def get_workers_health(db: Session = Depends(get_db)):
    """Worker and pipeline health status for admin/status dashboard."""
    pipeline_ok = True
    ocr_status = "ready"
    try:
        from app.core.generalized_pipeline import GeneralizedDocumentPipeline
        pipeline_ok = True
    except Exception as e:
        pipeline_ok = False
        ocr_status = f"unavailable: {str(e)}"

    waiting_count = db.query(FileModel).filter(FileModel.stage.in_(["Waiting", "Still reading"])).count()
    settings = get_app_settings()
    external_ai_enabled = bool(getattr(settings, "ENABLE_EXTERNAL_AI", False)) or os.getenv("ENABLE_EXTERNAL_AI", "false").lower() in ("true", "1")
    mem_snap = {}
    try:
        from app.core.memory_monitor import get_memory_snapshot
        mem_snap = get_memory_snapshot()
    except Exception:
        pass
    from app.core.email_verify import get_configured_provider_name
    email_verify_provider = get_configured_provider_name()
    return {
        "status": "healthy" if pipeline_ok else "degraded",
        "external_ai_enabled": external_ai_enabled,
        "external_ai_warning": "WARNING: External AI is enabled. Document content, extracted text and images may be transmitted to third-party APIs (Google Gemini, Groq, Anthropic)." if external_ai_enabled else None,
        "email_verify_provider": email_verify_provider,
        "email_verify_privacy_note": f"Recipient email checks send only the email address to {email_verify_provider} (never document content or personal data).",
        "google_client_id": os.getenv("GOOGLE_CLIENT_ID", "").strip() or None,
        "workers": {
            "status": "running",
            "mode": getattr(settings, "WORKER_MODE", "inprocess"),
            "active_tasks": waiting_count,
            "max_workers": int(getattr(settings, "BATCH_WORKERS", 4) or 4),
            "pipeline_ready": pipeline_ok,
            "ocr_status": ocr_status,
            "pdf_reader": "PyMuPDF",
        },
        "memory": mem_snap,
        "database": {
            "status": "connected",
            "type": "postgresql" if "postgres" in str(db.bind.url).lower() else "sqlite",
        }
    }


@router.get("/label-suggestions")
def get_label_suggestions(
    doc_type: Optional[str] = Query(None),
    user: Optional[UserModel] = Depends(get_optional_user),
    db: Session = Depends(get_db),
):
    """Return field label suggestions from taxonomy config and human review history."""
    suggestions: List[str] = []
    seen = set()

    def add_sug(text_val: Optional[str]):
        if not text_val:
            return
        clean = text_val.strip()
        if not clean or clean.startswith("Unlabelled") or clean == "(no label)":
            return
        if clean.lower() not in seen:
            seen.add(clean.lower())
            suggestions.append(clean)

    # 1. Config taxonomy field concepts
    doc_type_lower = (doc_type or "").lower().strip()
    taxonomy_path = os.path.abspath("config/taxonomy.yaml")
    if os.path.exists(taxonomy_path):
        try:
            import yaml
            with open(taxonomy_path, "r", encoding="utf-8") as f_tax:
                tax_data = yaml.safe_load(f_tax) or {}
                tax = tax_data.get("taxonomy", {})
                
                # Priority 1: Current doc_type field concepts
                if doc_type_lower in tax:
                    for c in tax[doc_type_lower].get("field_concepts", []):
                        add_sug(c.replace("_", " ").title())
                
                # Priority 2: Other document types field concepts
                for t_name, t_val in tax.items():
                    if t_name != doc_type_lower:
                        for c in t_val.get("field_concepts", []):
                            add_sug(c.replace("_", " ").title())
        except Exception as e:
            logger.warning(f"Failed to load taxonomy for label suggestions: {e}")

    # Priority 3: Labels from corrections table (previous user feedback/edits)
    try:
        corr_records = (
            db.query(CorrectionModel.new_label, CorrectionModel.label)
            .filter((CorrectionModel.new_label.isnot(None)) | (CorrectionModel.label.isnot(None)))
            .all()
        )
        for rec in corr_records:
            add_sug(rec[0])
            add_sug(rec[1])
    except Exception as e:
        logger.warning(f"Error reading corrections for suggestions: {e}")

    # Priority 4: Existing fields from other reviewed files
    try:
        distinct_fields = (
            db.query(FieldModel.label)
            .filter(FieldModel.label.isnot(None), FieldModel.label != "")
            .distinct()
            .all()
        )
        for (f_lbl,) in distinct_fields:
            add_sug(f_lbl)
    except Exception as e:
        logger.warning(f"Error reading field labels for suggestions: {e}")

    return {"suggestions": suggestions}


@router.put("/files/{file_id}/fields")
def update_file_fields(
    file_id: str,
    payload: UpdateFieldsRequest,
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    f = (
        db.query(FileModel)
        .join(BatchModel, BatchModel.id == FileModel.batch_id)
        .filter(FileModel.id == file_id, BatchModel.user_id == user.id)
        .first()
    )
    if not f:
        raise HTTPException(status_code=404, detail="File not found")

    # Part 3: Prevent duplicate labels in one document unless the schema allows a list
    seen_labels = set()
    list_allowed_labels = {"line_items", "items", "notes", "entries", "diagnoses", "medications", "procedures"}
    for item in payload.fields:
        lbl_clean = item.label.strip().lower()
        if not lbl_clean:
            continue
        is_list = lbl_clean.endswith("[]") or lbl_clean.endswith("_list") or lbl_clean in list_allowed_labels
        if not is_list and lbl_clean in seen_labels:
            raise HTTPException(
                status_code=400,
                detail=f"Duplicate label '{item.label.strip()}' is not allowed in this document unless defined as a list."
            )
        seen_labels.add(lbl_clean)

    # Record corrections for learning
    existing_fields = {fld.label: fld.original_value for fld in f.fields}

    # Delete old fields
    db.query(FieldModel).filter(FieldModel.file_id == f.id).delete()

    # Preserve document's own sequential reading order
    sorted_items = list(payload.fields)

    has_low_conf = False
    has_unlabelled = False
    for pos, item in enumerate(sorted_items):
        lbl = item.label.strip()
        val = item.value.strip()
        orig_lbl = (item.orig_label if item.orig_label is not None else lbl).strip()
        orig_val = (item.orig if item.orig is not None else val).strip()
        src = item.src or "read"
        conf = item.conf if item.conf is not None else 1.0
        stype = getattr(item, "structure_type", "label_value_pair") or "label_value_pair"
        sec = getattr(item, "section", None) or "Overview"
        order_val = getattr(item, "reading_order", None) or getattr(item, "order", None) or (pos + 1)

        if not lbl and not val:
            continue

        # Only standalone pairs without labels are unlabelled
        if not lbl and val and stype in ["label_value_pair", "pair"]:
            has_unlabelled = True

        # Detect edit: either label or value changed, or was marked edited
        is_edited = (lbl != orig_lbl) or (val != orig_val) or (src == "edited") or bool(item.is_edited)
        if is_edited and src != "added":
            src = "edited"
        elif not is_edited and src == "edited":
            src = "read"

        if conf < 0.85:
            has_low_conf = True

        meta_dict = {
            "value_confidence": item.val_conf if item.val_conf is not None else conf,
            "label_confidence": item.lbl_conf,
            "structure_type": stype,
            "structure_group": getattr(item, "structure_group", "fields") or "fields",
            "structure_confidence": getattr(item, "structure_confidence", 1.0) or 1.0,
            "region_id": getattr(item, "region_id", None),
            "section": sec,
            "reading_order": order_val,
            "reason": getattr(item, "reason", "") or "",
            "suggested_label": getattr(item, "suggested_label", "") or "",
            "hint": getattr(item, "hint", "") or "",
        }
        new_field = FieldModel(
            file_id=f.id,
            label=lbl,
            original_label=orig_lbl,
            value=val,
            original_value=orig_val,
            confidence=conf,
            source=src,
            is_edited=is_edited,
            position=pos,
            page=item.page or 1,
            bbox=json.dumps(item.bbox) if item.bbox else None,
            is_sensitive=bool(item.is_sensitive),
            meta_info=json.dumps(meta_dict),
        )
        db.add(new_field)

        # Record into corrections table for learning/feedback
        if is_edited and src != "added":
            who = user.email or user.name or str(user.id)
            pipe_ver = getattr(f, "pipeline_version", None) or "2.2.0"
            corr = CorrectionModel(
                user_id=user.id,
                who_edited=who,
                doc_type=f.doc_type or "Document",
                document_id=f.id,
                original_label=orig_lbl,
                new_label=lbl,
                label=lbl,
                original_value=orig_val,
                corrected_value=val,
                new_value=val,
                pipeline_version=pipe_ver,
                layout_hint=f.page_condition,
                created_at=datetime.now(timezone.utc),
            )
            db.add(corr)

    # Part 3: Count document as needing review if low confidence OR unlabelled fields exist
    f.status = "Done, check" if (has_low_conf or has_unlabelled) else "Done"
    db.commit()

    return {"message": "Saved successfully", "status": f.status}


class UpdateDocTypeRequest(BaseModel):
    doc_type: str


@router.patch("/files/{file_id}/type")
def update_file_document_type(
    file_id: str,
    payload: UpdateDocTypeRequest,
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Update or confirm document type for a file by reviewer."""
    f = (
        db.query(FileModel)
        .join(BatchModel, BatchModel.id == FileModel.batch_id)
        .filter(FileModel.id == file_id, BatchModel.user_id == user.id)
        .first()
    )
    if not f:
        raise HTTPException(status_code=404, detail="File not found")

    new_type = payload.doc_type.strip().replace("\x00", "")
    if not new_type:
        raise HTTPException(status_code=400, detail="Document type cannot be empty")

    timings_dict = {}
    if getattr(f, "stage_timings", None):
        try:
            timings_dict = json.loads(f.stage_timings)
        except Exception:
            timings_dict = {}
    timings_dict["reviewer_confirmed_type"] = new_type
    timings_dict["type_confidence"] = 1.0
    updated_timings = json.dumps(timings_dict)

    db.query(FileModel).filter(FileModel.id == f.id).update(
        {
            "doc_type": new_type,
            "status": "Reviewed",
            "stage": "Done",
            "stage_timings": updated_timings,
        },
        synchronize_session=False,
    )
    safe_commit(db)
    return {
        "message": "Document type confirmed successfully",
        "file_id": f.id,
        "doc_type": new_type,
        "status": "Reviewed",
    }


@router.get("/taxonomy/types")
@router.get("/admin/document-types")
def get_document_taxonomy_types():
    """Plain list of known document types visible to admins and reviewers."""
    from app.core.config_loader import ConfigLoader
    loader = ConfigLoader.get_instance()
    tax = loader.taxonomy
    types_list = []
    for k, v in tax.items():
        if k in ("unknown",):
            continue
        types_list.append({
            "id": k,
            "title": v.get("title", k.replace("_", " ").title()),
            "description": v.get("description", ""),
            "sample_keywords": v.get("keywords", [])[:6],
            "field_concepts": v.get("field_concepts", [])[:6],
        })

    return {
        "version": loader.taxonomy_metadata.get("version", "2.5.0"),
        "total_types": len(types_list),
        "types": types_list,
        "how_to_add_new_type": "Add the type entry with keywords, field_concepts, and structural_cues to backend/config/taxonomy.yaml and trigger retraining via scratch/train_classifier.py. No code changes required.",
    }


@router.post("/files/{file_id}/regions/{region_id}/reclassify")
def reclassify_region(
    file_id: str,
    region_id: str,
    payload: ReclassifyRegionRequest,
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    f = (
        db.query(FileModel)
        .join(BatchModel, BatchModel.id == FileModel.batch_id)
        .filter(FileModel.id == file_id, BatchModel.user_id == user.id)
        .first()
    )
    if not f:
        raise HTTPException(status_code=404, detail="File not found")

    new_type = payload.new_structure_type.strip().lower()
    regions = json.loads(f.regions_data) if getattr(f, "regions_data", None) else []
    target_region = None
    old_type = "other"

    for r in regions:
        if r.get("region_id") == region_id or r.get("id") == region_id:
            target_region = r
            old_type = r.get("structure_type", "other")
            r["structure_type"] = new_type
            r["region_id"] = region_id
            r["id"] = region_id
            break

    if not target_region:
        raise HTTPException(status_code=404, detail="Region not found")

    GROUP_MAP = {
        "label_value_pair": "fields",
        "form_row": "fields",
        "heading": "fields",
        "paragraph": "fields",
        "footnote": "fields",
        "header_footer": "fields",
        "watermark": "fields",
        "side_by_side": "fields",
        "other": "fields",
        "table": "tables",
        "list": "lists",
        "checkbox_group": "checkboxes",
        "signature_stamp": "signatures_and_stamps",
        "handwriting": "signatures_and_stamps",
        "image_logo": "images_and_charts",
        "chart_diagram": "images_and_charts",
        "barcode_qr": "codes",
    }
    new_group = GROUP_MAP.get(new_type, "fields")

    who = user.email or user.name or str(user.id)
    corr = CorrectionModel(
        user_id=user.id,
        who_edited=who,
        doc_type=f.doc_type or "Document",
        document_id=f.id,
        original_label=f"region_{region_id}:{old_type}",
        new_label=f"region_{region_id}:{new_type}",
        label=f"region_{region_id}:{new_type}",
        original_value=old_type,
        corrected_value=new_type,
        new_value=new_type,
        pipeline_version=getattr(f, "pipeline_version", "2.3.0"),
        layout_hint=f.page_condition,
        created_at=datetime.now(timezone.utc),
    )
    db.add(corr)

    # Update associated fields for this region
    for fld in f.fields:
        meta = {}
        if getattr(fld, "meta_info", None):
            try:
                meta = json.loads(fld.meta_info)
            except Exception:
                meta = {}
        if meta.get("region_id") == region_id:
            meta["structure_type"] = new_type
            meta["structure_group"] = new_group
            meta["structure_confidence"] = 1.0
            fld.meta_info = json.dumps(meta)
            fld.source = "edited"
            fld.is_edited = True

    f.regions_data = json.dumps(regions)
    db.commit()

    return {
        "message": "Region reclassified successfully",
        "region_id": region_id,
        "old_structure_type": old_type,
        "new_structure_type": new_type,
        "structure_group": new_group,
    }


@router.get("/corrections/export")
def export_corrections(
    format: str = Query("json", pattern="^(json|csv)$"),
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Part 3: Export review corrections table as JSON or CSV."""
    import csv
    import io
    from fastapi.responses import Response

    corrections = (
        db.query(CorrectionModel)
        .filter(CorrectionModel.user_id == user.id)
        .order_by(CorrectionModel.created_at.desc())
        .all()
    )

    data = [
        {
            "id": c.id,
            "document_id": c.document_id,
            "doc_type": c.doc_type,
            "original_label": c.original_label,
            "new_label": c.new_label or c.label,
            "original_value": c.original_value,
            "new_value": c.new_value or c.corrected_value,
            "who_edited": c.who_edited,
            "pipeline_version": c.pipeline_version,
            "timestamp": c.created_at.isoformat() if c.created_at else None,
        }
        for c in corrections
    ]

    if format == "json":
        return {"total": len(data), "corrections": data}
    
    # CSV format
    output = io.StringIO()
    writer = csv.DictWriter(
        output,
        fieldnames=[
            "id",
            "document_id",
            "doc_type",
            "original_label",
            "new_label",
            "original_value",
            "new_value",
            "who_edited",
            "pipeline_version",
            "timestamp",
        ],
    )
    writer.writeheader()
    for row in data:
        writer.writerow(row)
    
    csv_bytes = output.getvalue().encode("utf-8")
    return Response(
        content=csv_bytes,
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="corrections.csv"'},
    )


@router.post("/files/{file_id}/unlock")
def unlock_file(
    file_id: str,
    payload: UnlockFileRequest,
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Part 4, Point 2: Unlock a password-protected document."""
    f = (
        db.query(FileModel)
        .join(BatchModel, BatchModel.id == FileModel.batch_id)
        .filter(FileModel.id == file_id, BatchModel.user_id == user.id)
        .first()
    )
    if not f:
        raise HTTPException(status_code=404, detail="File not found")

    try:
        reader_res = UniversalDocumentReader.read_file(f.stored_path, password=payload.password)
        db.query(FieldModel).filter(FieldModel.file_id == f.id).delete()
        new_fields = []
        has_low_conf = False
        for pos, d in enumerate(reader_res.all_details):
            if d.confidence < 0.85:
                has_low_conf = True
            new_fields.append(FieldModel(
                file_id=f.id,
                label=d.label,
                value=d.value,
                original_value=d.value,
                confidence=d.confidence,
                source=d.source,
                position=pos,
                page=d.page,
                bbox=json.dumps(d.bbox) if d.bbox else None,
                is_sensitive=d.is_sensitive,
                detector_tag=getattr(d, "detector_tag", None),
            ))
        db.add_all(new_fields)
        f.doc_type = reader_res.doc_type
        f.page_count = reader_res.page_count
        f.status = "Done, check" if has_low_conf else "Done"
        f.stage = "Done"
        f.error = None
        db.commit()
        return {"message": "File unlocked successfully", "status": f.status}
    except Exception as e:
        if "password" in str(e).lower():
            raise HTTPException(status_code=400, detail="Incorrect password. This file is password protected.")
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/files/{file_id}/accept-all")
def accept_all_suggestions(
    file_id: str,
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Section 7: Accept all generated label suggestions for a document."""
    f = (
        db.query(FileModel)
        .join(BatchModel, BatchModel.id == FileModel.batch_id)
        .filter(FileModel.id == file_id, BatchModel.user_id == user.id)
        .first()
    )
    if not f:
        raise HTTPException(status_code=404, detail="File not found")

    registry = LearnedRegistry.get_instance()
    for fld in f.fields:
        meta = {}
        if fld.meta_info:
            try:
                meta = json.loads(fld.meta_info)
            except Exception:
                meta = {}
        sug_lbl = meta.get("suggested_label", "")
        if sug_lbl and not fld.label.strip():
            fld.label = sug_lbl
            fld.source = "verified by reviewer"
            fld.is_edited = True
            registry.record_feedback(f.doc_type or "Document", fld.original_label or "", sug_lbl, fld.value)
        elif fld.source == "generated":
            fld.source = "verified by reviewer"
            fld.is_edited = True

    has_low_conf = any(fld.confidence < 0.85 for fld in f.fields)
    has_empty = any(not fld.label.strip() for fld in f.fields)
    f.status = "Done, check" if (has_low_conf or has_empty) else "Done"
    db.commit()
    return {"message": "All suggestions accepted", "status": f.status}


@router.post("/files/{file_id}/promote-detail")
def promote_detail(
    file_id: str,
    payload: Dict[str, Any],
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Section 2: Promote a detail from More Details into Key Details."""
    field_id = payload.get("field_id")
    fld = (
        db.query(FieldModel)
        .join(FileModel, FileModel.id == FieldModel.file_id)
        .join(BatchModel, BatchModel.id == FileModel.batch_id)
        .filter(FieldModel.id == field_id, FileModel.id == file_id, BatchModel.user_id == user.id)
        .first()
    )
    if not fld:
        raise HTTPException(status_code=404, detail="Field not found")

    meta = {}
    if fld.meta_info:
        try:
            meta = json.loads(fld.meta_info)
        except Exception:
            meta = {}
    meta["is_promoted"] = True
    meta["in_more_details"] = False
    fld.meta_info = json.dumps(meta)
    db.commit()
    return {"message": "Detail promoted successfully"}


@router.post("/files/{file_id}/accept-split")
def accept_split(
    file_id: str,
    payload: Dict[str, Any],
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Section 4: Accept split suggestion for a mixed detail."""
    field_id = payload.get("field_id")
    fld = (
        db.query(FieldModel)
        .join(FileModel, FileModel.id == FieldModel.file_id)
        .join(BatchModel, BatchModel.id == FileModel.batch_id)
        .filter(FieldModel.id == field_id, FileModel.id == file_id, BatchModel.user_id == user.id)
        .first()
    )
    if not fld:
        raise HTTPException(status_code=404, detail="Field not found")

    meta = {}
    if fld.meta_info:
        try:
            meta = json.loads(fld.meta_info)
        except Exception:
            meta = {}
    meta["split_accepted"] = True
    fld.meta_info = json.dumps(meta)
    fld.is_edited = True
    db.commit()
    return {"message": "Split suggestion accepted"}


@router.post("/batches/{batch_id}/bulk-verify-clean")
def bulk_verify_clean(
    batch_id: str,
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Section 7: Bulk action for documents where every item is above the threshold."""
    batch = db.query(BatchModel).filter(BatchModel.id == batch_id, BatchModel.user_id == user.id).first()
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")

    verified_count = 0
    from sqlalchemy.orm import defer

    files_list = (
        db.query(FileModel)
        .options(defer(FileModel.preview_data), defer(FileModel.file_blob))
        .filter(FileModel.batch_id == batch.id)
        .all()
    )
    file_ids = [f.id for f in files_list]
    fields_by_file: Dict[str, List[Any]] = {}
    if file_ids:
        from collections import namedtuple
        _FldRow = namedtuple("_FldRow", [
            "id", "file_id", "label", "original_label", "value", "original_value",
            "confidence", "position", "source", "page", "bbox", "is_sensitive",
            "detector_tag", "is_edited", "meta_info",
        ])
        for row in db.query(
            FieldModel.id, FieldModel.file_id, FieldModel.label, FieldModel.original_label,
            FieldModel.value, FieldModel.original_value, FieldModel.confidence,
            FieldModel.position, FieldModel.source, FieldModel.page, FieldModel.bbox,
            FieldModel.is_sensitive, FieldModel.detector_tag, FieldModel.is_edited, FieldModel.meta_info,
        ).filter(FieldModel.file_id.in_(file_ids)).all():
            fields_by_file.setdefault(row[1], []).append(_FldRow(*row))
    all_overrides = (
        db.query(PersonalOverrideModel)
        .filter(PersonalOverrideModel.user_id == user.id)
        .order_by(PersonalOverrideModel.updated_at.asc())
        .all()
    )
    ov_by_file_id: Dict[str, List[PersonalOverrideModel]] = {}
    ov_by_sha: Dict[str, List[PersonalOverrideModel]] = {}
    for _ov in all_overrides:
        if _ov.file_id:
            ov_by_file_id.setdefault(_ov.file_id, []).append(_ov)
        if _ov.file_sha256:
            ov_by_sha.setdefault(_ov.file_sha256, []).append(_ov)
    from app.core.personal_details import deduplicate_personal_list, merge_personal_items_with_overrides
    for f in files_list:
        if f.status in ["Done, check", "Done"] and f.stage == "Done":
            all_clean = all(
                fld.confidence >= 0.85 and bool(fld.label.strip())
                for fld in fields_by_file.get(f.id, [])
            )
            if all_clean:
                f.status = "Done"
                f.check_reasons = None
                verified_count += 1
    db.commit()
    return {"message": f"Verified {verified_count} clean documents", "verified_count": verified_count}


def _render_preview_fallback_png(f: FileModel, stored_path: Optional[str]) -> bytes:
    """Render a readable PNG preview card for text/CSV/DOCX/XLSX/locked/blank/corrupted files."""
    from PIL import Image, ImageDraw, ImageFont

    lines: List[str] = []
    ext = os.path.splitext(f.original_name or "")[1].lower()
    err_l = (f.error or f.check_reasons or "").lower()

    if "password" in err_l or f.status == "Locked":
        lines = [
            "PASSWORD-PROTECTED DOCUMENT",
            "",
            f"File: {f.original_name}",
            "This file is encrypted.",
            "Enter the password in the panel to unlock and view all pages.",
        ]
    elif "blank" in err_l or f.doc_type == "Blank page":
        lines = [
            "BLANK PAGE",
            "",
            f"File: {f.original_name}",
            "No readable text or visual content was found on this page.",
        ]
    elif "empty" in err_l:
        lines = [
            "EMPTY FILE (0 KB)",
            "",
            f"File: {f.original_name}",
            "This uploaded file contains 0 bytes.",
        ]
    else:
        # Try raw_text_by_page first
        raw_txt = ""
        if getattr(f, "raw_text_by_page", None):
            try:
                parsed = json.loads(f.raw_text_by_page)
                if isinstance(parsed, dict) and parsed:
                    raw_txt = "\n".join(str(v) for v in parsed.values() if v)
            except Exception:
                pass
        if not raw_txt and stored_path and os.path.exists(stored_path):
            try:
                if ext in (".txt", ".csv", ".eml", ".json", ".md", ".log"):
                    with open(stored_path, "r", encoding="utf-8", errors="replace") as tf:
                        raw_txt = tf.read(6000)
                elif ext == ".docx":
                    import docx
                    d = docx.Document(stored_path)
                    raw_txt = "\n".join(p.text for p in d.paragraphs if p.text.strip())
                elif ext == ".xlsx":
                    import openpyxl
                    wb = openpyxl.load_workbook(stored_path, read_only=True, data_only=True)
                    ws = wb.active
                    rows_txt = []
                    for idx, row in enumerate(ws.iter_rows(values_only=True)):
                        if idx >= 40:
                            break
                        rows_txt.append(" | ".join("" if v is None else str(v) for v in row))
                    raw_txt = "\n".join(rows_txt)
            except Exception:
                pass

        if raw_txt.strip():
            import textwrap
            lines.append(f"Document: {f.original_name}")
            lines.append("-" * 60)
            for raw_line in raw_txt.splitlines():
                wrapped_parts = textwrap.wrap(raw_line, width=90) or [""]
                for wpart in wrapped_parts:
                    lines.append(wpart)
                    if len(lines) >= 48:
                        break
                if len(lines) >= 48:
                    break
        else:
            lines = [
                f"PREVIEW UNAVAILABLE ({ext or 'file'})",
                "",
                f"File: {f.original_name}",
                f"Status: {f.status or 'Unknown'}",
                f"Note: {f.error or f.check_reasons or 'Could not render page image.'}",
            ]

    height = max(420, min(1400, 80 + len(lines) * 24))
    img = Image.new("RGB", (900, height), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.load_default(size=15)
    except TypeError:
        font = ImageFont.load_default()
    y = 32
    for ln in lines:
        draw.text((32, y), ln, fill=(15, 23, 42), font=font)
        y += 24
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@router.get("/files/{file_id}/page/{page_num}")
@router.get("/files/{file_id}/pages/{page_num}")
def get_file_page_image(
    file_id: str,
    page_num: int = 1,
    view: str = "cleaned",
    db: Session = Depends(get_db),
):
    f = db.query(FileModel).filter(FileModel.id == file_id).first()
    if not f:
        raise HTTPException(status_code=404, detail="File record not found")

    # Fast path for single-page image files: serve raw bytes directly (<10ms instead of PIL+cv2+re-encode)
    if page_num == 1 and f.stored_path and os.path.exists(f.stored_path):
        ext = os.path.splitext(f.stored_path)[1].lower()
        if ext in (".png", ".jpg", ".jpeg", ".webp", ".bmp"):
            mime_map = {
                ".png": "image/png",
                ".jpg": "image/jpeg",
                ".jpeg": "image/jpeg",
                ".webp": "image/webp",
                ".bmp": "image/bmp",
            }
            try:
                from PIL import Image
                with Image.open(f.stored_path) as chk_img:
                    chk_img.verify()
                with open(f.stored_path, "rb") as img_fp:
                    raw_bytes = img_fp.read()
                return Response(
                    content=raw_bytes,
                    media_type=mime_map.get(ext, "image/png"),
                    headers={"Cache-Control": "private, max-age=3600"},
                )
            except Exception:
                png_bytes = _render_preview_fallback_png(f, f.stored_path)
                return Response(
                    content=png_bytes,
                    media_type="image/png",
                    headers={"Cache-Control": "private, max-age=3600"},
                )

        if ext in (".txt", ".csv", ".tsv", ".eml", ".msg", ".json", ".md", ".log", ".docx", ".xlsx", ".doc", ".xls", ".rtf", ".odt", ".ods", ".pptx", ".ppt", ".html", ".xml"):
            png_bytes = _render_preview_fallback_png(f, f.stored_path)
            return Response(
                content=png_bytes,
                media_type="image/png",
                headers={"Cache-Control": "private, max-age=3600"},
            )

    # If original view requested, return un-preprocessed raw page from disk
    if view == "original" and f.stored_path and os.path.exists(f.stored_path):
        ext = os.path.splitext(f.stored_path)[1].lower()
        if ext in [".png", ".jpg", ".jpeg", ".tiff", ".tif", ".bmp"]:
            try:
                import cv2
                raw_img = cv2.imread(f.stored_path)
                if raw_img is not None:
                    _, raw_buf = cv2.imencode(".png", raw_img)
                    return Response(content=raw_buf.tobytes(), media_type="image/png")
            except Exception:
                pass

    # Cleaned preview (default): serve from Postgres preview_data
    if page_num == 1 and f.preview_data:
        try:
            import base64
            png_bytes = base64.b64decode(f.preview_data)
            return Response(content=png_bytes, media_type="image/png")
        except Exception as e:
            logger.warning(f"Error decoding preview_data for {file_id}: {e}")

    # 2. Render from disk if stored path exists (supports multi-frame images & tall stacked images)
    if f.stored_path and os.path.exists(f.stored_path):
        try:
            ext = os.path.splitext(f.stored_path)[1].lower()
            if ext in (".tif", ".tiff", ".png", ".apng", ".gif", ".webp", ".jpg", ".jpeg", ".bmp"):
                from PIL import Image, ImageSequence
                with Image.open(f.stored_path) as pil_img:
                    n_frames = getattr(pil_img, "n_frames", 1)
                    if n_frames > 1:
                        frames = list(ImageSequence.Iterator(pil_img))
                        target_idx = max(0, min(len(frames) - 1, page_num - 1))
                        buf = io.BytesIO()
                        frames[target_idx].convert("RGB").save(buf, format="PNG")
                        return Response(content=buf.getvalue(), media_type="image/png")
                import cv2
                from app.core.layout_extractor import split_tall_image_into_pages
                raw_img = cv2.imread(f.stored_path)
                if raw_img is not None:
                    slices = split_tall_image_into_pages(raw_img)
                    if len(slices) > 1:
                        target_idx = max(0, min(len(slices) - 1, page_num - 1))
                        _, s_buf = cv2.imencode(".png", slices[target_idx])
                        return Response(content=s_buf.tobytes(), media_type="image/png")
            if ext == ".pdf":
                import fitz
                with fitz.open(f.stored_path) as pdf_doc:
                    if not pdf_doc.needs_pass and len(pdf_doc) > 0:
                        target_idx = max(0, min(len(pdf_doc) - 1, page_num - 1))
                        pix = pdf_doc[target_idx].get_pixmap(dpi=110)
                        jpg_bytes = pix.tobytes("jpeg", jpg_quality=75)
                        return Response(
                            content=jpg_bytes,
                            media_type="image/jpeg",
                            headers={"Cache-Control": "private, max-age=3600"},
                        )
            if ext in (".txt", ".csv", ".tsv", ".eml", ".msg", ".json", ".md", ".log", ".docx", ".xlsx", ".doc", ".xls", ".rtf", ".odt", ".ods", ".pptx", ".ppt", ".html", ".xml"):
                png_bytes = _render_preview_fallback_png(f, f.stored_path)
                return Response(
                    content=png_bytes,
                    media_type="image/png",
                    headers={"Cache-Control": "private, max-age=3600"},
                )
            png_bytes = render_page_to_png_bytes(f.stored_path, page_num=page_num, dpi=150)
            return Response(
                content=png_bytes,
                media_type="image/png",
                headers={"Cache-Control": "private, max-age=3600"},
            )
        except Exception:
            png_bytes = _render_preview_fallback_png(f, f.stored_path)
            return Response(content=png_bytes, media_type="image/png")

    png_bytes = _render_preview_fallback_png(f, f.stored_path)
    return Response(content=png_bytes, media_type="image/png")


@router.delete("/batches/{batch_id}")
def delete_batch(
    batch_id: str,
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    from app.core.retention import delete_batch_with_history

    batch = (
        db.query(BatchModel)
        .filter(BatchModel.id == batch_id, BatchModel.user_id == user.id)
        .first()
    )
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")

    res = delete_batch_with_history(db, batch, outcome="deleted", actor=f"user:{user.id}")
    return {"message": "Batch deleted successfully", **res}


@router.delete("/batches")
def clear_all_batches(
    confirm: Optional[str] = Query(None),
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    from app.core.retention import delete_batch_with_history

    batches = db.query(BatchModel).filter(BatchModel.user_id == user.id).all()
    if not batches:
        return {"message": "All batches cleared successfully", "batches_removed": 0, "files_removed": 0}
    if (confirm or "").strip() != "DELETE ALL":
        raise HTTPException(
            status_code=400,
            detail="Type DELETE ALL to confirm removing all batches and files.",
        )

    total_files_removed = 0
    for b in batches:
        out = delete_batch_with_history(db, b, outcome="deleted_all", actor=f"user:{user.id}")
        total_files_removed += int(out.get("files_removed", 0))
    return {
        "message": "All batches cleared successfully",
        "batches_removed": len(batches),
        "files_removed": total_files_removed,
    }


@router.post("/batches/{batch_id}/extend")
def extend_batch_retention(
    batch_id: str,
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Extend a batch's retention window when allowed by administrator policy."""
    from app.core.retention import get_retention_policy
    from app.models.db import AuditEventModel

    pol = get_retention_policy(db)
    if not pol.get("allow_user_extend", True):
        raise HTTPException(status_code=403, detail="Retention extensions are disabled by the administrator.")

    batch = db.query(BatchModel).filter(BatchModel.id == batch_id, BatchModel.user_id == user.id).first()
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")

    ext_days = int(pol.get("retention_days") or batch.retention_days or 30)
    now = datetime.now(timezone.utc)
    base = batch.expires_at if batch.expires_at else now
    if base.tzinfo is None:
        base = base.replace(tzinfo=timezone.utc)
    new_exp = max(now, base) + timedelta(days=ext_days)
    batch.expires_at = new_exp
    batch.warned_14d = False
    batch.warned_7d = False
    batch.warned_1d = False
    db.add(
        AuditEventModel(
            event_id=str(uuid.uuid4()),
            document_uid=f"batch:{batch.id}",
            sha256=hashlib.sha256(batch.id.encode("utf-8")).hexdigest(),
            event_type="BATCH_RETENTION_EXTENDED",
            stage_name=f"user:{user.id}",
            status="SUCCESS",
            payload_json=json.dumps({"batch_id": batch.id, "extended_days": ext_days, "new_expires_at": new_exp.isoformat()}),
        )
    )
    safe_commit(db)
    return {
        "ok": True,
        "expires_at": new_exp.isoformat(),
        "kept_label": f"Kept until {new_exp.strftime('%d %b %Y, %H:%M UTC')}",
    }


def _require_admin(user: UserModel) -> None:
    if (getattr(user, "role", "uploader") or "uploader").lower() != "admin":
        raise HTTPException(status_code=403, detail="Administrator role required.")


@router.get("/retention")
def read_retention_policy(
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    from app.core.retention import get_retention_policy
    return get_retention_policy(db)


class UpdateRetentionRequest(BaseModel):
    retention_days: Optional[int] = None
    allow_user_extend: bool = True


@router.put("/admin/retention")
def update_retention_policy(
    payload: UpdateRetentionRequest,
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_admin(user)
    from app.core.retention import set_retention_policy
    return set_retention_policy(db, user, payload.retention_days, payload.allow_user_extend)


@router.post("/admin/retention/sweep")
def trigger_retention_sweep(
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_admin(user)
    from app.core.retention import run_retention_and_cleanup_sweep
    return run_retention_and_cleanup_sweep(db)


@router.get("/admin/system-health")
def admin_system_health(
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_admin(user)
    from app.core.backup_manager import check_backup_age_and_alert
    from app.core.email_verify import get_configured_provider_name, get_last_provider_diagnostic
    from app.core.retention import cleanup_temp_and_logs, get_system_disk_memory_health

    cleanup = cleanup_temp_and_logs(downloads_dir=DOWNLOADS_DIR)
    health = get_system_disk_memory_health(db)
    backup_dir = os.getenv("BACKUP_LOCAL_DIR", "/home/opc/backups")
    backup_status = check_backup_age_and_alert(backup_dir)
    return {
        "system": health,
        "temp_cleanup": cleanup,
        "backup_status": backup_status,
        "email_verify_diagnostic": {
            "provider": get_configured_provider_name(),
            "key_configured": bool(os.getenv("EMAIL_VERIFY_API_KEY", "").strip()),
            **get_last_provider_diagnostic(),
        },
    }


@router.post("/admin/backups/run")
def admin_run_backup(
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_admin(user)
    from app.core.backup_manager import create_encrypted_backup, verify_backup

    dest_dir = os.getenv("BACKUP_LOCAL_DIR", "/home/opc/backups")
    res = create_encrypted_backup(dest_dir=dest_dir, data_dir="data")
    ok, info = verify_backup(res["enc_path"], res["sha_path"])
    res["verified"] = ok
    res["verify_info"] = info
    return res


class AdminRestoreRequest(BaseModel):
    backup_filename: str


@router.post("/admin/backups/restore")
def admin_restore_backup(
    payload: AdminRestoreRequest,
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_admin(user)
    from app.core.backup_manager import restore_from_backup
    from app.models.db import AuditEventModel

    dest_dir = os.getenv("BACKUP_LOCAL_DIR", "/home/opc/backups")
    safe_name = os.path.basename(payload.backup_filename)
    enc_path = os.path.join(dest_dir, safe_name)
    if not os.path.exists(enc_path):
        raise HTTPException(status_code=404, detail="Backup file not found")

    target_db = os.getenv("DATABASE_URL", "sqlite:///./data/ecm_pipeline.db")
    out = restore_from_backup(enc_path, target_db, "data")
    db.add(
        AuditEventModel(
            event_id=str(uuid.uuid4()),
            document_uid="system:restore",
            sha256=hashlib.sha256(safe_name.encode("utf-8")).hexdigest(),
            event_type="ADMIN_BACKUP_RESTORED",
            stage_name=f"admin:{user.id}",
            status="SUCCESS",
            payload_json=json.dumps({"backup_file": safe_name, "elapsed_sec": out.get("elapsed_sec")}),
        )
    )
    safe_commit(db)
    return out


@router.get("/batches/{batch_id}/download")
def download_batch_zip(
    batch_id: str,
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    batch = (
        db.query(BatchModel)
        .filter(BatchModel.id == batch_id, BatchModel.user_id == user.id)
        .first()
    )
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")

    zip_buffer = io.BytesIO()
    with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_STORED) as zf:
        # 1. Add files sorted by final document type (following reviewer corrections)
        for f in batch.files:
            if os.path.exists(f.stored_path):
                # Clean folder name based on final doc_type
                clean_type_folder = re.sub(r'[\\/*?:"<>|]', '_', f.doc_type or "General document").strip()
                zf.write(f.stored_path, arcname=f"sorted_by_type/{clean_type_folder}/{f.original_name}")
                rel = (f.relative_path or f.original_name).replace("\\", "/").lstrip("/")
                zf.write(f.stored_path, arcname=f"original_documents/{rel}")

        # 2. Group files by final document type (each document type gets its own set of columns)
        groups: Dict[str, List[FileModel]] = {}
        for f in batch.files:
            t = f.doc_type or "General document"
            groups.setdefault(t, []).append(f)

        # 3. Build results.xlsx (one sheet per document type + Line Items + Structured Details)
        wb = openpyxl.Workbook()
        wb.remove(wb.active)  # Remove default initial sheet

        # 3a. Line items & tables as separate rows linked to their file
        ws_line_items = wb.create_sheet(title="Line Items & Tables")
        li_header = ["File", "Document Type", "Page", "Table / Section", "Row #", "Description", "Quantity", "Unit Price", "Total Amount", "Extra Data"]
        ws_line_items.append(li_header)
        line_items_csv_rows = [li_header]

        for f in batch.files:
            tbls = []
            if getattr(f, "tables_data", None):
                try:
                    tbls = json.loads(f.tables_data) if isinstance(f.tables_data, str) else (f.tables_data or [])
                except Exception:
                    tbls = []
            for t_idx, tbl in enumerate(tbls):
                t_name = tbl.get("name") or f"Table {t_idx + 1}"
                t_page = tbl.get("page", 1)
                rows = tbl.get("rows", [])
                for r_idx, row_cells in enumerate(rows):
                    if isinstance(row_cells, dict):
                        cells_list = list(row_cells.values())
                    elif isinstance(row_cells, (list, tuple)):
                        cells_list = list(row_cells)
                    else:
                        cells_list = [str(row_cells)]
                    desc = str(cells_list[0] or "").strip() if len(cells_list) > 0 else ""
                    qty = str(cells_list[1] or "").strip() if len(cells_list) > 1 else ""
                    price = str(cells_list[2] or "").strip() if len(cells_list) > 2 else ""
                    amt = str(cells_list[3] or "").strip() if len(cells_list) > 3 else ""
                    extra = "; ".join(str(c or "").strip() for c in cells_list[4:]) if len(cells_list) > 4 else ""
                    li_row = [f.original_name, f.doc_type or "Document", t_page, t_name, r_idx + 1, desc, qty, price, amt, extra]
                    ws_line_items.append(li_row)
                    line_items_csv_rows.append(li_row)

        def _safe_csv_cell(v):
            s = "" if v is None else str(v)
            if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
                return "'" + s
            return s

        def _safe_csv_row(r):
            return [_safe_csv_cell(c) for c in r]

        li_csv_buf = io.StringIO()
        li_writer = csv.writer(li_csv_buf, quoting=csv.QUOTE_MINIMAL)
        for r in line_items_csv_rows:
            li_writer.writerow(_safe_csv_row(r))
        zf.writestr("line_items.csv", li_csv_buf.getvalue().encode("utf-8-sig"))

        # 3b. Structured Details sheet
        ws_struct = wb.create_sheet(title="Structured Details")
        ws_struct.append(["File", "Page", "Section", "Label", "Value", "Type", "Order"])
        struct_csv_buf = io.StringIO()
        struct_csv_writer = csv.writer(struct_csv_buf, quoting=csv.QUOTE_MINIMAL)
        struct_csv_writer.writerow(["File", "Page", "Section", "Label", "Value", "Type", "Order"])

        for f in batch.files:
            for fld in f.fields:
                meta = {}
                if getattr(fld, "meta_info", None):
                    try:
                        meta = json.loads(fld.meta_info)
                    except Exception:
                        meta = {}
                sec = meta.get("section", "Overview")
                stype = meta.get("structure_type", "label_value_pair")
                order = meta.get("reading_order", fld.position + 1)
                val_clean = (fld.value or "").strip()
                if val_clean in ("-", '"-"', "'-'", "--", "N/A"):
                    val_clean = ""
                row_item = [f.original_name, fld.page or 1, sec, fld.label, val_clean, stype, order]
                struct_csv_writer.writerow(_safe_csv_row(row_item))
                ws_struct.append(row_item)

        zf.writestr("structured_details.csv", struct_csv_buf.getvalue().encode("utf-8-sig"))

        # 3c. One sheet and one CSV per document type (no run of empty columns!)
        global_csv_buffer = io.StringIO()
        global_csv_writer = csv.writer(global_csv_buffer, quoting=csv.QUOTE_MINIMAL)

        for doc_type, group_files in groups.items():
            clean_type_title = re.sub(r"[\\/*?:\[\]]", "_", doc_type).strip()[:31]
            ws = wb.create_sheet(title=clean_type_title)

            # Columns: only the union of non-empty labels for THIS document type
            group_labels = []
            for f in group_files:
                for fld in f.fields:
                    clean_l = (fld.label or "").strip()
                    if clean_l and clean_l not in group_labels:
                        group_labels.append(clean_l)

            sheet_header = ["File"] + group_labels + ["Status"]
            ws.append(sheet_header)

            type_csv_buf = io.StringIO()
            type_csv_writer = csv.writer(type_csv_buf, quoting=csv.QUOTE_MINIMAL)
            type_csv_writer.writerow(_safe_csv_row(sheet_header))

            # Global CSV header for section
            global_csv_writer.writerow(_safe_csv_row([f"=== {doc_type} ({len(group_files)} files) ==="]))
            global_csv_writer.writerow(_safe_csv_row(sheet_header))

            for f in group_files:
                field_map = {}
                for fld in f.fields:
                    val_c = (fld.value or "").strip()
                    if val_c in ("-", '"-"', "'-'", "--", "N/A"):
                        val_c = ""
                    lbl_c = (fld.label or "").strip()
                    if lbl_c not in field_map:
                        field_map[lbl_c] = val_c
                    elif val_c and val_c not in field_map[lbl_c]:
                        field_map[lbl_c] += "; " + val_c

                row = [f.original_name]
                for lbl in group_labels:
                    row.append(field_map.get(lbl, ""))
                row.append(f.status)

                ws.append(row)
                type_csv_writer.writerow(row)
                global_csv_writer.writerow(row)

            global_csv_writer.writerow([])
            clean_filename = re.sub(r'[\\/*?:"<>|]', '_', doc_type).strip()
            zf.writestr(f"by_type/{clean_filename}.csv", type_csv_buf.getvalue().encode("utf-8-sig"))

        global_csv_bytes = global_csv_buffer.getvalue().encode("utf-8-sig")
        zf.writestr("index.csv", global_csv_bytes)
        zf.writestr("results.csv", global_csv_bytes)

        excel_buffer = io.BytesIO()
        wb.save(excel_buffer)
        zf.writestr("results.xlsx", excel_buffer.getvalue())

    zip_buffer.seek(0)
    filename = f"batch_{batch.id[:8]}_results.zip"
    return StreamingResponse(
        zip_buffer,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/files/{file_id}/retry")
def retry_file(
    file_id: str,
    background_tasks: BackgroundTasks,
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Re-run AI extraction for a specific file and update results."""
    f = db.query(FileModel).filter(FileModel.id == file_id).first()
    if not f:
        raise HTTPException(status_code=404, detail="File not found")

    batch = db.query(BatchModel).filter(BatchModel.id == f.batch_id, BatchModel.user_id == user.id).first()
    if not batch:
        raise HTTPException(status_code=403, detail="Not authorized")

    # Clear previous error or fields
    db.query(FieldModel).filter(FieldModel.file_id == f.id).delete()
    f.stage = "Reading"
    f.status = "Reading"
    f.error = None
    f.finished_at = None
    db.commit()

    # Re-run processing fresh immediately so frontend gets updated result
    try:
        process_file_background(f.id, None, True)
    except Exception as e:
        logger.error(f"Error retrying file {file_id}: {e}", exc_info=True)

    db.refresh(f)
    return {
        "message": "File extraction reprocessed",
        "file_id": f.id,
        "stage": f.stage,
        "status": f.status,
        "type": f.doc_type,
        "check_reasons": f.check_reasons
    }


@router.post("/batches/{batch_id}/retry-rate-limited")
def retry_batch_rate_limited(
    batch_id: str,
    background_tasks: BackgroundTasks,
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Re-run AI extraction for all files in a batch that hit rate limits or failed."""
    batch = db.query(BatchModel).filter(BatchModel.id == batch_id, BatchModel.user_id == user.id).first()
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")

    retried_ids = []
    # First pass: retry failed, rate-limited, error, or empty files
    for f in batch.files:
        is_rl = False
        for fld in f.fields:
            if "rate limit" in str(fld.value).lower():
                is_rl = True
                break
        if is_rl or f.stage == "Failed" or not f.fields or f.error:
            db.query(FieldModel).filter(FieldModel.file_id == f.id).delete()
            f.stage = "Reading"
            f.status = "Reading"
            f.error = None
            f.finished_at = None
            retried_ids.append(f.id)
            background_tasks.add_task(process_file_background, f.id, None, True)

    # If all were marked done but user requested a full re-process, retry all
    if not retried_ids:
        for f in batch.files:
            db.query(FieldModel).filter(FieldModel.file_id == f.id).delete()
            f.stage = "Reading"
            f.status = "Reading"
            f.error = None
            f.finished_at = None
            retried_ids.append(f.id)
            background_tasks.add_task(process_file_background, f.id, None, True)

    db.commit()
    return {"message": f"Retrying {len(retried_ids)} files", "retried_count": len(retried_ids), "file_ids": retried_ids}


@router.post("/files/{file_id}/reprocess")
def reprocess_file(
    file_id: str,
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Reprocess a document with the latest GeneralizedDocumentPipeline version."""
    f = db.query(FileModel).filter(FileModel.id == file_id).first()
    if not f:
        raise HTTPException(status_code=404, detail="File not found")
    batch = db.query(BatchModel).filter(BatchModel.id == f.batch_id, BatchModel.user_id == user.id).first()
    if not batch:
        raise HTTPException(status_code=403, detail="Not authorized")

    if not os.path.exists(f.stored_path):
        raise HTTPException(status_code=404, detail="Underlying document file not found on disk")

    from app.core.generalized_pipeline import GeneralizedDocumentPipeline
    pipeline = GeneralizedDocumentPipeline()
    result = pipeline.process_file(f.stored_path)

    # Update database record
    f.doc_type = result["type"]
    f.pipeline_version = result["pipeline_version"]
    f.stage = "Done"
    f.status = "Done"
    f.error = None
    f.tables_data = json.dumps(result.get("tables", []))

    # Replace existing fields with the generalized pipeline extraction
    db.query(FieldModel).filter(FieldModel.file_id == f.id).delete()
    for idx, field in enumerate(result["fields"]):
        fld_record = FieldModel(
            file_id=f.id,
            label=field["label"],
            value=field["value"],
            original_value=field["value"],
            confidence=field["confidence"],
            source="pipeline",
            position=idx,
            page=field["page"],
            is_sensitive=False,
        )
        db.add(fld_record)

    db.commit()
    return {
        "message": "File reprocessed successfully",
        "file_id": f.id,
        "pipeline_version": result["pipeline_version"],
        "result": result,
    }


class UpdateTablesRequest(BaseModel):
    tables: List[Dict[str, Any]]


@router.put("/files/{file_id}/tables")
@router.post("/files/{file_id}/tables")
def update_file_tables(
    file_id: str,
    payload: UpdateTablesRequest,
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    f = (
        db.query(FileModel)
        .join(BatchModel, BatchModel.id == FileModel.batch_id)
        .filter(FileModel.id == file_id, BatchModel.user_id == user.id)
        .first()
    )
    if not f:
        raise HTTPException(status_code=404, detail="File not found")

    with _sqlite_write_lock:
        f.tables_data = json.dumps(payload.tables)
        safe_commit(db)

    return {"message": "Tables updated successfully", "tables": payload.tables}


@router.get("/account/export")
def export_account_data(
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Full account export (JSON + CSV + 30-Day Expiry README) for Render free Postgres backup."""

    batches = db.query(BatchModel).filter(BatchModel.user_id == user.id).all()

    account_export = {
        "user_id": user.id,
        "user_name": user.name,
        "user_email": user.email,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "total_batches": len(batches),
        "batches": [],
    }

    csv_rows = []
    csv_rows.append([
        "batch_id", "batch_name", "file_id", "file_name", "document_type",
        "file_status", "field_label", "field_value", "confidence",
        "is_sensitive", "is_edited", "original_value", "page", "created_at"
    ])

    for b in batches:
        b_dict = {
            "batch_id": b.id,
            "batch_name": b.name,
            "created_at": b.created_at.isoformat() if b.created_at else None,
            "files": [],
        }
        for f in b.files:
            f_dict = {
                "file_id": f.id,
                "original_name": f.original_name,
                "relative_path": f.relative_path,
                "document_type": f.doc_type,
                "status": f.status,
                "stage": f.stage,
                "error": f.error,
                "check_reasons": f.check_reasons,
                "document_summary": f.document_summary,
                "created_at": f.created_at.isoformat() if f.created_at else None,
                "finished_at": f.finished_at.isoformat() if f.finished_at else None,
                "fields": [],
            }
            for fld in f.fields:
                f_dict["fields"].append({
                    "label": fld.label,
                    "value": fld.value,
                    "confidence": fld.confidence,
                    "is_sensitive": fld.is_sensitive,
                    "is_edited": fld.is_edited,
                    "original_value": fld.original_value,
                    "page": fld.page,
                })
                csv_rows.append([
                    b.id,
                    b.name or "",
                    f.id,
                    f.original_name or "",
                    f.doc_type or "",
                    f.status or "",
                    fld.label or "",
                    fld.value or "",
                    str(fld.confidence or ""),
                    str(bool(fld.is_sensitive)),
                    str(bool(fld.is_edited)),
                    fld.original_value or "",
                    str(fld.page or 1),
                    f.created_at.isoformat() if f.created_at else "",
                ])
            b_dict["files"].append(f_dict)
        account_export["batches"].append(b_dict)

    json_bytes = json.dumps(account_export, indent=2, ensure_ascii=False).encode("utf-8")

    csv_buf = io.StringIO()
    writer = csv.writer(csv_buf, quoting=csv.QUOTE_MINIMAL)
    for row in csv_rows:
        writer.writerow(row)
    csv_bytes = csv_buf.getvalue().encode("utf-8")

    readme_content = (
        "================================================================================\n"
        "IMPORTANT NOTICE: RENDER FREE POSTGRESQL 30-DAY EXPIRY & DATA RETENTION\n"
        "================================================================================\n\n"
        "Render free-tier PostgreSQL databases expire and are deleted exactly 30 days\n"
        "after creation.\n\n"
        "To ensure zero data loss:\n"
        "1. Regularly export your account data using the 'Export Account Data' feature\n"
        "   in your dashboard before the 30-day mark.\n"
        "2. When your 30-day Render database expires, provision a new free database\n"
        "   instance in Render Dashboard, update the DATABASE_URL environment variable\n"
        "   in your Render Web Service settings, and redeploy.\n"
        "3. This archive contains:\n"
        "   - account_data.json: Complete structured dump of all batches, files, and fields.\n"
        "   - account_data.csv: Tabular representation of all extracted key-value records.\n"
        "   - README_30_DAY_EXPIRY.txt: This maintenance and recovery guide.\n\n"
        f"Export Timestamp: {datetime.now(timezone.utc).isoformat()}\n"
        f"Account ID: {user.id}\n"
        f"Account Email: {user.email}\n"
        "================================================================================\n"
    ).encode("utf-8")

    zip_buffer = io.BytesIO()
    with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_STORED) as zf:
        zf.writestr("account_data.json", json_bytes)
        zf.writestr("account_data.csv", csv_bytes)
        zf.writestr("README_30_DAY_EXPIRY.txt", readme_content)

    zip_bytes = zip_buffer.getvalue()
    filename = f"account_backup_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}.zip"
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'}
    )



