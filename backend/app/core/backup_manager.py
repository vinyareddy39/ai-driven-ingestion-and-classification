"""Encrypted off-server backup, verification, 7-daily/4-weekly retention, alerting, and restore."""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import smtplib
import ssl
import subprocess
import tarfile
import tempfile
import time
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr
from typing import Any, Dict, List, Optional, Tuple

from cryptography.fernet import Fernet, InvalidToken


def _get_backup_fernet(key_override: Optional[str] = None) -> Fernet:
    raw = (key_override or os.getenv("BACKUP_ENCRYPTION_KEY", "")).strip()
    if not raw:
        raise ValueError("BACKUP_ENCRYPTION_KEY is not configured")
    import base64
    try:
        dec = base64.urlsafe_b64decode(raw.encode("utf-8"))
        if len(dec) == 32:
            return Fernet(raw.encode("utf-8"))
    except Exception:
        pass
    derived = base64.urlsafe_b64encode(hashlib.sha256(raw.encode("utf-8")).digest())
    return Fernet(derived)


def send_owner_alert_email(subject: str, body: str) -> Optional[str]:
    """Send an operational alert (backup failure, >36h stale backup, disk >=70%/85%) via verified-TLS SMTP."""
    host = os.getenv("SMTP_HOST", "").strip()
    port = int(os.getenv("SMTP_PORT", "587") or "587")
    user = os.getenv("SMTP_USER", "").strip()
    smtp_pw = os.getenv("SMTP_PASSWORD", "")
    from_email = os.getenv("SMTP_FROM_EMAIL", "").strip() or user
    from_name = os.getenv("SMTP_FROM_NAME", "Document Reader Ops").strip()
    to_email = os.getenv("OWNER_ALERT_EMAIL", "").strip() or from_email
    if not host or not from_email or not to_email:
        return "SMTP or OWNER_ALERT_EMAIL is not configured"

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = formataddr((from_name, from_email))
    msg["To"] = to_email
    msg.set_content(body)
    tls_ctx = ssl.create_default_context()
    try:
        if port == 465:
            with smtplib.SMTP_SSL(host, port, timeout=15, context=tls_ctx) as srv:
                if user and smtp_pw:
                    srv.login(user, smtp_pw)
                srv.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=15) as srv:
                srv.ehlo()
                srv.starttls(context=tls_ctx)
                srv.ehlo()
                if user and smtp_pw:
                    srv.login(user, smtp_pw)
                srv.send_message(msg)
        return None
    except Exception as exc:
        return f"Alert email failed: {type(exc).__name__}"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _export_db_snapshot(db_url: str, out_dir: str) -> Tuple[str, Dict[str, int]]:
    """Dump DB (SQLite file copy or pg_dump SQL) and return (dump_path, table_counts)."""
    from app.models.db import (
        BatchHistoryModel,
        BatchModel,
        FieldModel,
        FileModel,
        UserModel,
        get_db_session,
    )

    db = get_db_session()
    try:
        counts = {
            "users": db.query(UserModel).count(),
            "batches": db.query(BatchModel).count(),
            "files": db.query(FileModel).count(),
            "fields": db.query(FieldModel).count(),
            "batch_history": db.query(BatchHistoryModel).count(),
        }
    finally:
        db.close()

    if db_url.startswith("sqlite:///"):
        import sqlite3
        src_path = db_url.replace("sqlite:///", "", 1)
        dst_path = os.path.join(out_dir, "db_dump.sqlite")
        if os.path.exists(src_path):
            s_conn = sqlite3.connect(src_path)
            d_conn = sqlite3.connect(dst_path)
            try:
                s_conn.backup(d_conn)
            finally:
                d_conn.close()
                s_conn.close()
        else:
            open(dst_path, "wb").close()
        return dst_path, counts

    dst_path = os.path.join(out_dir, "db_dump.sql")
    res = subprocess.run(
        ["pg_dump", db_url, "-f", dst_path],
        capture_output=True,
        text=True,
        timeout=120,
    )
    if res.returncode != 0:
        raise RuntimeError(f"pg_dump failed: {res.stderr.strip()}")
    return dst_path, counts


def create_encrypted_backup(
    dest_dir: str,
    data_dir: str,
    db_url: Optional[str] = None,
    encryption_key: Optional[str] = None,
    now_utc: Optional[datetime] = None,
) -> Dict[str, Any]:
    """
    Create an encrypted backup (.tar.gz.enc + .sha256) of database + data_dir.
    Tags weekly backups on Sundays (or if none exist) and prunes to last 7 daily + 4 weekly.
    """
    now = now_utc or datetime.now(timezone.utc)
    os.makedirs(dest_dir, exist_ok=True)
    fernet = _get_backup_fernet(encryption_key)
    target_db = db_url or os.getenv("DATABASE_URL", "sqlite:///./data/ecm_pipeline.db")

    is_weekly = (now.weekday() == 6)
    tag = f"weekly-{now.strftime('%Y%m%d-%H%M%S')}" if is_weekly else f"daily-{now.strftime('%Y%m%d-%H%M%S')}"
    enc_name = f"ecm-backup-{tag}.tar.gz.enc"
    sha_name = f"ecm-backup-{tag}.sha256"
    enc_path = os.path.join(dest_dir, enc_name)
    sha_path = os.path.join(dest_dir, sha_name)

    with tempfile.TemporaryDirectory(prefix="ecm_bk_") as tmp:
        dump_path, counts = _export_db_snapshot(target_db, tmp)
        with open(dump_path, "rb") as f:
            db_sha = _sha256_bytes(f.read())

        manifest = {
            "created_at": now.isoformat(),
            "tag": tag,
            "db_file": os.path.basename(dump_path),
            "db_sha256": db_sha,
            "counts": counts,
        }
        manifest_path = os.path.join(tmp, "manifest.json")
        with open(manifest_path, "w", encoding="utf-8") as mf:
            json.dump(manifest, mf, indent=2)

        tar_buf = io.BytesIO()
        with tarfile.open(fileobj=tar_buf, mode="w:gz") as tf:
            tf.add(manifest_path, arcname="manifest.json")
            tf.add(dump_path, arcname=os.path.basename(dump_path))
            if data_dir and os.path.exists(data_dir):
                tf.add(data_dir, arcname="data")

        enc_bytes = fernet.encrypt(tar_buf.getvalue())
        enc_sha = _sha256_bytes(enc_bytes)

    with open(enc_path, "wb") as ef:
        ef.write(enc_bytes)
    with open(sha_path, "w", encoding="utf-8") as sf:
        sf.write(f"{enc_sha}  {enc_name}\n")

    uploaded_remote = _upload_to_s3_if_configured(enc_path, sha_path, enc_name, sha_name)
    pruned = prune_old_backups(dest_dir, keep_daily=7, keep_weekly=4)

    return {
        "ok": True,
        "enc_path": enc_path,
        "sha_path": sha_path,
        "sha256": enc_sha,
        "size_bytes": len(enc_bytes),
        "counts": counts,
        "uploaded_remote": uploaded_remote,
        "pruned": pruned,
        "created_at": now.isoformat(),
    }


def _upload_to_s3_if_configured(enc_path: str, sha_path: str, enc_name: str, sha_name: str) -> bool:
    target = os.getenv("BACKUP_TARGET", "").strip().lower()
    bucket = os.getenv("BACKUP_BUCKET", "").strip()
    if target not in ("s3", "r2", "b2") or not bucket:
        return False
    import boto3

    client = boto3.client(
        "s3",
        endpoint_url=os.getenv("BACKUP_ENDPOINT_URL", "").strip() or None,
        aws_access_key_id=os.getenv("BACKUP_ACCESS_KEY", "").strip() or None,
        aws_secret_access_key=os.getenv("BACKUP_SECRET_KEY", "").strip() or None,
        region_name=os.getenv("BACKUP_REGION", "auto").strip() or "auto",
    )
    prefix = os.getenv("BACKUP_PREFIX", "ecm-backups/").strip()
    client.upload_file(enc_path, bucket, f"{prefix}{enc_name}")
    client.upload_file(sha_path, bucket, f"{prefix}{sha_name}")
    return True


def prune_old_backups(dest_dir: str, keep_daily: int = 7, keep_weekly: int = 4) -> List[str]:
    """Keep last 7 daily and last 4 weekly backups; remove older ones."""
    if not os.path.exists(dest_dir):
        return []
    files = sorted(
        [f for f in os.listdir(dest_dir) if f.endswith(".tar.gz.enc")],
        reverse=True,
    )
    daily = [f for f in files if "daily-" in f]
    weekly = [f for f in files if "weekly-" in f]
    to_remove = daily[keep_daily:] + weekly[keep_weekly:]
    removed: List[str] = []
    for fname in to_remove:
        p = os.path.join(dest_dir, fname)
        sp = p.replace(".tar.gz.enc", ".sha256")
        for x in (p, sp):
            if os.path.exists(x):
                os.remove(x)
                removed.append(os.path.basename(x))
    return removed


def verify_backup(enc_path: str, sha_path: Optional[str] = None, encryption_key: Optional[str] = None) -> Tuple[bool, Dict[str, Any]]:
    """Verify SHA-256 sidecar, decrypt archive in memory, and verify inner manifest + db dump checksum."""
    if not os.path.exists(enc_path):
        return False, {"error": "Backup file missing"}
    with open(enc_path, "rb") as f:
        enc_bytes = f.read()

    actual_sha = _sha256_bytes(enc_bytes)
    if sha_path and os.path.exists(sha_path):
        with open(sha_path, "r", encoding="utf-8") as sf:
            expected_sha = sf.read().strip().split()[0]
        if actual_sha != expected_sha:
            return False, {"error": "SHA-256 checksum mismatch (corrupted backup)"}

    try:
        fernet = _get_backup_fernet(encryption_key)
        tar_bytes = fernet.decrypt(enc_bytes)
    except (InvalidToken, Exception):
        return False, {"error": "Backup decryption failed (corrupted or wrong key)"}

    try:
        with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:gz") as tf:
            mf = tf.extractfile("manifest.json")
            if not mf:
                return False, {"error": "manifest.json missing in backup"}
            manifest = json.loads(mf.read().decode("utf-8"))
            db_member = tf.extractfile(manifest["db_file"])
            if not db_member:
                return False, {"error": "Database dump missing in backup"}
            db_sha = _sha256_bytes(db_member.read())
            if db_sha != manifest.get("db_sha256"):
                return False, {"error": "Inner database dump checksum mismatch"}
            return True, manifest
    except Exception as exc:
        return False, {"error": f"Archive read failed: {type(exc).__name__}"}


def restore_from_backup(
    enc_path: str,
    target_sqlite_or_pg_url: str,
    target_data_dir: str,
    encryption_key: Optional[str] = None,
) -> Dict[str, Any]:
    """Restore an encrypted backup into a clean DB and data directory. Returns timing & restored manifest."""
    t0 = time.monotonic()
    ok, info = verify_backup(enc_path, enc_path.replace(".tar.gz.enc", ".sha256"), encryption_key=encryption_key)
    if not ok:
        raise RuntimeError(info.get("error", "Backup verification failed"))

    fernet = _get_backup_fernet(encryption_key)
    with open(enc_path, "rb") as f:
        tar_bytes = fernet.decrypt(f.read())

    os.makedirs(target_data_dir, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ecm_restore_") as tmp:
        with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:gz") as tf:
            tf.extractall(tmp)
        db_file_path = os.path.join(tmp, info["db_file"])
        if target_sqlite_or_pg_url.startswith("sqlite:///"):
            dst_db = target_sqlite_or_pg_url.replace("sqlite:///", "", 1)
            os.makedirs(os.path.dirname(os.path.abspath(dst_db)), exist_ok=True)
            shutil.copy2(db_file_path, dst_db)
        else:
            res = subprocess.run(
                ["psql", target_sqlite_or_pg_url, "-f", db_file_path],
                capture_output=True,
                text=True,
                timeout=180,
            )
            if res.returncode != 0:
                raise RuntimeError(f"psql restore failed: {res.stderr.strip()}")

        extracted_data = os.path.join(tmp, "data")
        if os.path.exists(extracted_data):
            shutil.copytree(extracted_data, target_data_dir, dirs_exist_ok=True)

    return {
        "ok": True,
        "elapsed_sec": round(time.monotonic() - t0, 3),
        "manifest": info,
    }


def check_backup_age_and_alert(dest_dir: str, max_age_hours: int = 36) -> Dict[str, Any]:
    """Check newest backup age; alert owner by email if missing or older than 36 hours."""
    if not os.path.exists(dest_dir):
        send_owner_alert_email("ALERT: No backups found", f"Backup directory {dest_dir} does not exist.")
        return {"healthy": False, "reason": "No backup directory", "age_hours": None}
    files = sorted([f for f in os.listdir(dest_dir) if f.endswith(".tar.gz.enc")], reverse=True)
    if not files:
        send_owner_alert_email("ALERT: No backups found", f"No encrypted backups exist in {dest_dir}.")
        return {"healthy": False, "reason": "No backups found", "age_hours": None}
    newest = os.path.join(dest_dir, files[0])
    mtime = datetime.fromtimestamp(os.path.getmtime(newest), tz=timezone.utc)
    age_hours = (datetime.now(timezone.utc) - mtime).total_seconds() / 3600.0
    if age_hours > max_age_hours:
        send_owner_alert_email(
            "ALERT: Document Reader backup is stale (>36h)",
            f"Newest backup {files[0]} is {age_hours:.1f} hours old (limit: {max_age_hours}h).",
        )
        return {"healthy": False, "reason": f"Backup is {age_hours:.1f}h old (> {max_age_hours}h)", "age_hours": round(age_hours, 1), "latest": files[0]}
    return {"healthy": True, "age_hours": round(age_hours, 1), "latest": files[0]}
