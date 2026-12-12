#!/usr/bin/env python3
"""Daily off-server encrypted backup, verification, 36h staleness check, and disk alert runner."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core.backup_manager import (
    check_backup_age_and_alert,
    create_encrypted_backup,
    send_owner_alert_email,
    verify_backup,
)
from app.core.retention import cleanup_temp_and_logs, get_system_disk_memory_health
from app.models.db import get_db_session, init_db


def main() -> int:
    init_db()
    dest_dir = os.getenv("BACKUP_LOCAL_DIR", "/home/opc/backups")
    data_dir = os.getenv("ECM_DATA_DIR", "data")
    try:
        res = create_encrypted_backup(dest_dir=dest_dir, data_dir=data_dir)
        ok, info = verify_backup(res["enc_path"], res["sha_path"])
        if not ok:
            send_owner_alert_email("ALERT: Backup verification failed", f"Error: {info.get('error')}")
            print(f"VERIFY_FAIL: {info}")
            return 1
        print(f"BACKUP_OK: {res['enc_path']} sha256={res['sha256']} remote={res['uploaded_remote']} counts={res['counts']}")
    except Exception as exc:
        send_owner_alert_email("ALERT: Daily backup failed", f"Backup error: {type(exc).__name__}: {exc}")
        print(f"BACKUP_FAIL: {exc}")
        return 1

    age_status = check_backup_age_and_alert(dest_dir)
    cleanup_temp_and_logs(downloads_dir=os.path.join(data_dir, "downloads"))
    db = get_db_session()
    try:
        health = get_system_disk_memory_health(db)
        print(f"HEALTH: disk={health['disk_pct']}% mem={health['mem_pct']}% age_ok={age_status['healthy']}")
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
