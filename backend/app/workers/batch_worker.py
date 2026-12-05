"""Standalone Batch File Worker Service.

Polls pipeline_jobs (queue_name='batch_files') using PostgreSQL FOR UPDATE SKIP LOCKED
(or atomic status claim on SQLite), executes file processing via process_file_background,
handles recoverable retries, and releases idle AI/OCR models under memory pressure.

Run: python -m app.workers.batch_worker
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import logging
import os
import signal
import time
from typing import Optional

from app.core.memory_monitor import release_unused_models_if_needed
from app.core.settings import get_app_settings
from app.models.db import PipelineJobModel, get_db_session, init_db

logger = logging.getLogger("ecm.batch_worker")
_SHUTDOWN_REQUESTED = False


def _handle_signal(signum, _frame):
    global _SHUTDOWN_REQUESTED
    logger.info(f"Received signal {signum}; shutting down batch worker...")
    _SHUTDOWN_REQUESTED = True


def claim_next_batch_job(db, visibility_timeout_sec: int = 300) -> Optional[PipelineJobModel]:
    """Atomically claim one QUEUED or stale PROCESSING batch_files job."""
    now = datetime.now(timezone.utc)
    stale_cutoff = now - timedelta(seconds=visibility_timeout_sec)
    is_postgres = "postgres" in (get_app_settings().DATABASE_URL or "").lower()

    q = (
        db.query(PipelineJobModel)
        .filter(
            PipelineJobModel.queue_name == "batch_files",
            (PipelineJobModel.status == "QUEUED")
            | ((PipelineJobModel.status == "PROCESSING") & (PipelineJobModel.claimed_at < stale_cutoff)),
        )
        .order_by(PipelineJobModel.id.asc())
    )
    job = q.with_for_update(skip_locked=True).first() if is_postgres else q.first()
    if not job:
        return None

    job.status = "PROCESSING"
    job.claimed_at = now
    job.retry_count = (job.retry_count or 0) + 1
    db.commit()
    db.refresh(job)
    return job


def execute_batch_job(job: PipelineJobModel, max_retries: int = 3) -> bool:
    """Process one claimed batch file job and update job state."""
    from app.api.routes_documents import process_file_background

    payload = json.loads(job.payload_json or "{}")
    file_id = payload.get("file_id")
    db = get_db_session()
    try:
        if not file_id:
            raise ValueError("Missing file_id in batch_files job payload")

        process_file_background(file_id)

        row = db.query(PipelineJobModel).filter(PipelineJobModel.id == job.id).first()
        if row:
            row.status = "COMPLETED"
            row.error_message = None
            db.commit()
        return True
    except Exception as exc:
        logger.error(f"Batch job {job.job_id} (file_id={file_id}) failed: {exc}")
        row = db.query(PipelineJobModel).filter(PipelineJobModel.id == job.id).first()
        if row:
            if (row.retry_count or 0) < max_retries:
                row.status = "QUEUED"
            else:
                row.status = "FAILED"
            row.error_message = str(exc)[:500]
            db.commit()
        return False
    finally:
        db.close()
        release_unused_models_if_needed()


def run_batch_worker(poll_interval: float = 1.0, max_jobs: Optional[int] = None) -> int:
    """Main polling loop for standalone batch worker."""
    init_db()
    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    processed = 0
    logger.info("Standalone batch worker started (queue=batch_files).")
    while not _SHUTDOWN_REQUESTED:
        db = get_db_session()
        try:
            job = claim_next_batch_job(db)
        finally:
            db.close()

        if job:
            execute_batch_job(job)
            processed += 1
            if max_jobs is not None and processed >= max_jobs:
                break
        else:
            if max_jobs is not None and processed > 0:
                break
            time.sleep(poll_interval)
    return processed


if __name__ == "__main__":
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
    run_batch_worker()
