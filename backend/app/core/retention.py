"""Transparent retention policy, expiry warnings, non-PII history tombstones, and disk/temp cleanup."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from app.core.backup_manager import send_owner_alert_email
from app.models.db import (
    AuditEventModel,
    BatchHistoryModel,
    BatchModel,
    FieldModel,
    FileModel,
    PersonalCorrectionLogModel,
    PersonalOverrideModel,
    SystemSettingModel,
    UserModel,
)

_DISK_ALERT_SENT: Dict[int, datetime] = {}


def get_retention_policy(db: Session) -> Dict[str, Any]:
    """Return current admin retention policy: retention_days (int or None=until deleted), allow_user_extend."""
    row_days = db.query(SystemSettingModel).filter(SystemSettingModel.key == "retention_days").first()
    row_ext = db.query(SystemSettingModel).filter(SystemSettingModel.key == "allow_user_extend").first()
    days: Optional[int] = None
    if row_days and row_days.value not in ("", "none", "null", "until_deleted"):
        try:
            v = int(row_days.value)
            if v > 0:
                days = v
        except ValueError:
            days = None
    allow_extend = True
    if row_ext:
        allow_extend = row_ext.value.strip().lower() in ("true", "1", "yes")
    return {
        "retention_days": days,
        "mode": "days" if days is not None else "until_deleted",
        "allow_user_extend": allow_extend,
        "updated_by": row_days.updated_by if row_days else None,
        "updated_at": row_days.updated_at.isoformat() if row_days and row_days.updated_at else None,
    }


def set_retention_policy(
    db: Session,
    admin_user: UserModel,
    retention_days: Optional[int],
    allow_user_extend: bool = True,
) -> Dict[str, Any]:
    """Administrator-only update of retention policy, with audit log."""
    val_days = str(int(retention_days)) if (retention_days is not None and retention_days > 0) else "until_deleted"
    val_ext = "true" if allow_user_extend else "false"
    for k, v in (("retention_days", val_days), ("allow_user_extend", val_ext)):
        row = db.query(SystemSettingModel).filter(SystemSettingModel.key == k).first()
        if row:
            row.value = v
            row.updated_by = admin_user.email
        else:
            db.add(SystemSettingModel(key=k, value=v, updated_by=admin_user.email))

    db.add(
        AuditEventModel(
            event_id=str(uuid.uuid4()),
            document_uid="system:retention",
            sha256=hashlib.sha256(val_days.encode("utf-8")).hexdigest(),
            event_type="RETENTION_POLICY_UPDATED",
            stage_name="admin",
            status="SUCCESS",
            payload_json=json.dumps({
                "admin_id": admin_user.id,
                "retention_days": retention_days,
                "allow_user_extend": allow_user_extend,
            }),
        )
    )
    db.commit()
    return get_retention_policy(db)


def delete_batch_with_history(
    db: Session,
    batch: BatchModel,
    outcome: str,
    actor: str,
    now_utc: Optional[datetime] = None,
) -> Dict[str, Any]:
    """
    Delete all personal info, extracted values, and stored files for a batch,
    while keeping a strictly non-PII BatchHistoryModel tombstone + audit entry.
    """
    now = now_utc or datetime.now(timezone.utc)
    date_str = now.strftime("%Y-%m-%d %H:%M UTC")
    file_rows = db.query(FileModel.id, FileModel.stored_path, FileModel.stage).filter(FileModel.batch_id == batch.id).all()
    file_ids = [r[0] for r in file_rows]
    total_files = len(file_rows)
    done_files = sum(1 for r in file_rows if r[2] == "Done")

    for _fid, spath, _st in file_rows:
        if spath and os.path.exists(spath):
            try:
                os.remove(spath)
            except OSError:
                pass

    field_count = 0
    if file_ids:
        field_count = db.query(FieldModel).filter(FieldModel.file_id.in_(file_ids)).delete(synchronize_session=False)
        db.query(PersonalOverrideModel).filter(PersonalOverrideModel.file_id.in_(file_ids)).delete(synchronize_session=False)
        db.query(PersonalCorrectionLogModel).filter(PersonalCorrectionLogModel.file_id.in_(file_ids)).delete(synchronize_session=False)
        db.query(FileModel).filter(FileModel.batch_id == batch.id).delete(synchronize_session=False)

    if outcome == "expired":
        reason_text = f"Expired and deleted on {date_str}"
        event_type = "BATCH_EXPIRED_PURGED"
    elif outcome == "deleted_all":
        reason_text = f"Removed via Delete all batches on {date_str}"
        event_type = "BATCH_DELETED_ALL"
    else:
        reason_text = f"Deleted by user on {date_str}"
        event_type = "BATCH_DELETED"

    history = BatchHistoryModel(
        batch_id=batch.id,
        user_id=batch.user_id,
        batch_name=batch.name,
        uploaded_at=batch.created_at,
        file_count=total_files,
        status_summary=f"{done_files}/{total_files} done",
        outcome=outcome,
        reason_text=reason_text,
        deleted_at=now,
    )
    db.add(history)
    db.add(
        AuditEventModel(
            event_id=str(uuid.uuid4()),
            document_uid=f"batch:{batch.id}",
            sha256=hashlib.sha256(batch.id.encode("utf-8")).hexdigest(),
            event_type=event_type,
            stage_name=actor,
            status="SUCCESS",
            payload_json=json.dumps({
                "batch_id": batch.id,
                "user_id": batch.user_id,
                "files_removed": total_files,
                "fields_removed": field_count,
                "outcome": outcome,
            }),
        )
    )
    db.query(BatchModel).filter(BatchModel.id == batch.id).delete(synchronize_session=False)
    db.commit()
    return {"files_removed": total_files, "fields_removed": field_count, "reason_text": reason_text}


def run_retention_and_cleanup_sweep(db: Session, now_utc: Optional[datetime] = None) -> Dict[str, Any]:
    """Process 14/7/1-day expiry warnings and purge expired batches into non-PII history rows."""
    now = now_utc or datetime.now(timezone.utc)
    expired_count = 0
    warned_count = 0

    batches = db.query(BatchModel).filter(BatchModel.expires_at.isnot(None)).all()
    for b in batches:
        exp = b.expires_at if b.expires_at.tzinfo else b.expires_at.replace(tzinfo=timezone.utc)
        if now >= exp:
            delete_batch_with_history(db, b, outcome="expired", actor="system:retention", now_utc=now)
            expired_count += 1
            continue

        remaining = exp - now
        days_left = remaining.total_seconds() / 86400.0
        owner = db.query(UserModel).filter(UserModel.id == b.user_id).first()
        user_email = owner.email if owner else None

        if days_left <= 1.0 and not b.warned_1d:
            b.warned_1d = True
            warned_count += 1
            if user_email:
                _send_expiry_warning_email(user_email, b.name, exp, 1)
        elif days_left <= 7.0 and not b.warned_7d:
            b.warned_7d = True
            warned_count += 1
            if user_email:
                _send_expiry_warning_email(user_email, b.name, exp, 7)
        elif days_left <= 14.0 and not b.warned_14d:
            b.warned_14d = True
            warned_count += 1
            if user_email:
                _send_expiry_warning_email(user_email, b.name, exp, 14)

    db.commit()
    return {"expired_purged": expired_count, "warnings_sent": warned_count}


def _send_expiry_warning_email(recipient: str, batch_name: str, expires_at: datetime, days_window: int) -> None:
    """Send a non-PII expiry warning email to the batch owner."""
    import smtplib
    import ssl
    from email.message import EmailMessage
    from email.utils import formataddr

    host = os.getenv("SMTP_HOST", "").strip()
    port = int(os.getenv("SMTP_PORT", "587") or "587")
    user = os.getenv("SMTP_USER", "").strip()
    pw = os.getenv("SMTP_PASSWORD", "")
    from_email = os.getenv("SMTP_FROM_EMAIL", "").strip() or user
    if not host or not from_email:
        return

    msg = EmailMessage()
    msg["Subject"] = f"Action needed: '{batch_name}' expires in <= {days_window} day(s)"
    msg["From"] = formataddr(("Document Reader", from_email))
    msg["To"] = recipient
    msg.set_content(
        f"Hello,\n\n"
        f"Your upload '{batch_name}' is scheduled to expire and be permanently deleted on "
        f"{expires_at.strftime('%Y-%m-%d %H:%M UTC')}.\n\n"
        f"Sign in to Document Reader to export a ZIP/CSV copy or extend its retention before expiry.\n"
    )
    tls_ctx = ssl.create_default_context()
    try:
        with smtplib.SMTP(host, port, timeout=10) as srv:
            srv.ehlo()
            srv.starttls(context=tls_ctx)
            srv.ehlo()
            if user and pw:
                srv.login(user, pw)
            srv.send_message(msg)
    except Exception:
        pass


def cleanup_temp_and_logs(downloads_dir: str = "data/downloads", max_temp_mb: int = 200, max_age_hours: int = 24) -> Dict[str, Any]:
    """Automatically remove stale temporary export files and enforce size limits."""
    removed_files = 0
    freed_bytes = 0
    if not os.path.exists(downloads_dir):
        return {"removed_files": 0, "freed_bytes": 0}

    now_ts = datetime.now(timezone.utc).timestamp()
    entries = []
    for fname in os.listdir(downloads_dir):
        fpath = os.path.join(downloads_dir, fname)
        if os.path.isfile(fpath):
            st = os.stat(fpath)
            entries.append((st.st_mtime, st.st_size, fpath))

    # Delete files older than max_age_hours first
    remaining = []
    for mtime, sz, fpath in sorted(entries):
        if (now_ts - mtime) > (max_age_hours * 3600):
            try:
                os.remove(fpath)
                removed_files += 1
                freed_bytes += sz
            except OSError:
                pass
        else:
            remaining.append((mtime, sz, fpath))

    # Enforce total size cap
    total_sz = sum(x[1] for x in remaining)
    limit_bytes = max_temp_mb * 1024 * 1024
    for _mtime, sz, fpath in remaining:
        if total_sz <= limit_bytes:
            break
        try:
            os.remove(fpath)
            total_sz -= sz
            removed_files += 1
            freed_bytes += sz
        except OSError:
            pass

    return {"removed_files": removed_files, "freed_bytes": freed_bytes}


def get_system_disk_memory_health(db: Session, path: str = "/") -> Dict[str, Any]:
    """Measure disk & memory, estimate remaining file capacity, and alert owner at 70% / 85% disk use."""
    import psutil

    usage = shutil.disk_usage(path)
    disk_pct = round((usage.used / usage.total) * 100.0, 1) if usage.total else 0.0
    vm = psutil.virtual_memory()
    file_count = db.query(FileModel).count()
    # Empirical ~14.1 MB per 100 files (~0.141 MB/file) on this app; keep 15% safety headroom
    usable_free = max(0, usage.free - int(usage.total * 0.15))
    est_more_files = int(usable_free / (141 * 1024))

    now = datetime.now(timezone.utc)
    for thresh in (85, 70):
        if disk_pct >= thresh:
            last = _DISK_ALERT_SENT.get(thresh)
            if not last or (now - last) > timedelta(hours=6):
                _DISK_ALERT_SENT[thresh] = now
                send_owner_alert_email(
                    f"ALERT: Server disk usage at {disk_pct}% (>= {thresh}%)",
                    f"Disk {path} is at {disk_pct}% ({usage.free / (1024**3):.2f} GB free of {usage.total / (1024**3):.2f} GB).",
                )
            break

    return {
        "disk_total_gb": round(usage.total / (1024**3), 2),
        "disk_used_gb": round(usage.used / (1024**3), 2),
        "disk_free_gb": round(usage.free / (1024**3), 2),
        "disk_pct": disk_pct,
        "disk_alert_level": "critical_85" if disk_pct >= 85 else ("warning_70" if disk_pct >= 70 else "ok"),
        "mem_total_mb": round(vm.total / (1024**2), 1),
        "mem_avail_mb": round(vm.available / (1024**2), 1),
        "mem_pct": round(vm.percent, 1),
        "current_files_count": file_count,
        "estimated_additional_files_capacity": est_more_files,
        "estimated_growth_per_100_files_mb": 14.1,
    }
