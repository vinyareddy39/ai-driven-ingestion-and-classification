# Deployment & Operations Guide

## 1. Production Topology

| Layer | Host / Platform | Notes |
| :--- | :--- | :--- |
| **Primary Frontend** | GitHub Pages (`https://vinyareddy39.github.io/ai-driven-ingestion-and-classification/`) | Built via `.github/workflows/` with `VITE_API_URL=https://ecm-project.duckdns.org` |
| **Fallback Frontend** | Vercel (`https://ai-driven-ingestion-and-classificat.vercel.app`) | Proxies `/api/*` through `vercel.json` (useful on networks blocking `*.duckdns.org`) |
| **Backend & Database** | Oracle Cloud Always Free VM (`130.210.0.165`) | Docker containers `ecm-backend` (FastAPI) and `ecm-postgres` (PostgreSQL) |
| **Reverse Proxy & TLS** | Nginx + Certbot (Let's Encrypt) | Terminates HTTPS for `ecm-project.duckdns.org` and proxies to backend port `8000` |

---

## 2. Container & Persistence Setup

- `ecm-backend` and `ecm-postgres` run with `--restart unless-stopped` so services recover automatically on container crash or VM reboot.
- Persistent volumes store:
  - PostgreSQL data (`ecm-postgres`)
  - Uploaded files, model caches, and category clusters (`/data/storage`, `/data/models`, `/data/categories`)
- On container startup, `lifespan()` in `backend/app/api/app.py` launches `_recover_orphaned_files()` to re-dispatch any files left in `Waiting` or `Still reading` from the previous 24 hours, and starts the hourly `retention-sweep` background thread.

---

## 3. Encrypted Off-Server Backups

Implemented in `backend/app/core/backup_manager.py` and `backend/scripts/offserver_backup.py`:
- Packages PostgreSQL dump + `/data/storage` into a **Fernet-encrypted** archive (`BACKUP_ENCRYPTION_KEY`) with SHA-256 checksum verification.
- Uploads to an S3-compatible off-server destination (`boto3` supporting AWS S3, Cloudflare R2, or Backblaze B2).
- Retains **7 daily** and **4 weekly** backups, pruning older archives automatically.
- Sends an alert email (`BACKUP_ALERT_EMAIL`) if a backup fails or the latest verified backup is older than 36 hours.
- Admins can trigger a backup or restore from `/api/admin/backups/run` and `/api/admin/backups/restore`.

---

## 4. Retention & Disk Health

Implemented in `backend/app/core/retention.py`:
- Admins configure retention days via `PUT /api/admin/retention`.
- Every hour, `run_retention_and_cleanup_sweep()` sends 14-day, 7-day, and 1-day expiry warnings, deletes expired files and PII, and records a non-PII summary in `batch_history`.
- `get_system_disk_memory_health()` monitors disk and RAM usage and alerts administrators at 70% and 85% disk utilization.

---

## 5. Google OAuth & SMTP Owner Configuration

- **Google OAuth**: Create an External Web Application Client ID in Google Cloud Console with authorized JavaScript origins for `vinyareddy39.github.io`, `*.vercel.app`, and `http://localhost:5173`. Set `GOOGLE_CLIENT_ID` on the server and `VITE_GOOGLE_CLIENT_ID` in the frontend build.
- **SMTP & Email Verification**: Configure `SMTP_HOST`, `SMTP_PORT=587`, `SMTP_USERNAME`, `SMTP_PASSWORD` (e.g., Brevo or Gmail App Password), `SMTP_FROM_EMAIL`, and optionally `EMAIL_VERIFY_PROVIDER` + `EMAIL_VERIFY_API_KEY` + `EMAIL_WEBHOOK_SECRET` in `backend/.env` and restart `ecm-backend`.
