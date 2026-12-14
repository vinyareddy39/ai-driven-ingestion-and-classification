# API Reference

The live FastAPI application (`backend/app/api/app.py`) mounts two active routers (`auth_router` and `documents_router`, both prefixed with `/api`) plus root/health endpoints.

> **Note on Legacy/Unmounted Routers:** The repository also contains `routes_v1.py`, `routes_ingest.py`, `routes_review.py`, `routes_reprocess.py`, and `routes_observability.py`. These routers are **not** mounted in `create_app()` in `backend/app/api/app.py`.

---

## 1. Health & System Endpoints (`app.py`)

| Method | Path | Description |
| :--- | :--- | :--- |
| `GET` | `/`, `/health`, `/healthz`, `/health/ready`, `/api/health` | Service readiness and database connection status |
| `GET` | `/health/workers`, `/api/health/workers`, `/api/admin/workers/health` | Worker pool status and queue health |
| `GET` | `/taxonomy/types`, `/api/taxonomy/types`, `/api/admin/document-types` | Supported document taxonomy classes from `taxonomy.yaml` |

---

## 2. Authentication & Identity (`routes_auth.py`, prefix `/api`)

| Method | Path | Auth | Description |
| :--- | :--- | :--- | :--- |
| `POST` | `/api/register` | Public | Register a new user account (`email`, `password`, `name`) |
| `POST` | `/api/login` | Public | Authenticate with email/password and return JWT bearer token (lockout after 5 failures) |
| `POST` | `/api/auth/google` | Public | Verify Google ID token (`google_sub`), create/sign in isolated Google user (`uploader` role) |
| `POST` | `/api/auth/link-google` | Bearer | Link a Google account to an existing password account after confirming password |
| `POST` | `/api/logout` | Bearer | End current user session |
| `GET` | `/api/me` | Bearer | Return current authenticated user profile and role |

---

## 3. Batches, Files & Processing (`routes_documents.py`, prefix `/api`)

| Method | Path | Description |
| :--- | :--- | :--- |
| `POST` | `/api/batches` | Create a new upload batch |
| `POST` | `/api/batches/{batch_id}/files` | Upload files into batch (validates magic bytes, max 500 files / 500 MB) |
| `POST` | `/api/batches/{batch_id}/presign` | Generate presigned upload URL when `STORAGE_BACKEND=s3` |
| `POST` | `/api/batches/{batch_id}/files/complete` | Complete presigned/multipart file registration |
| `POST` | `/api/batches/{batch_id}/start` | Dispatch batch files to async worker pool |
| `GET` | `/api/batches` | List active batches for the current user |
| `GET` | `/api/batches/history` | List non-PII batch history (deleted/expired batches) |
| `GET` | `/api/batches/{batch_id}` | Get batch status, file list, extracted fields, and timing (heavy blobs deferred) |
| `GET` | `/api/batches/{batch_id}/files` | List files in a batch |
| `DELETE` | `/api/batches/{batch_id}` | Delete a batch and record non-PII history |
| `DELETE` | `/api/batches` | Delete all batches for the current user (with history recording) |
| `GET` | `/api/batches/{batch_id}/download` | Export batch results as ZIP (files + CSV/JSON index) |
| `POST` | `/api/batches/{batch_id}/retry-rate-limited` | Re-queue rate-limited/failed files in a batch |
| `POST` | `/api/batches/{batch_id}/bulk-verify-clean` | Bulk-mark high-confidence clean files as verified |
| `POST` | `/api/batches/{batch_id}/extend` | Extend batch retention expiry date |

---

## 4. Document Review, Editing & Personal Info (`routes_documents.py`)

| Method | Path | Description |
| :--- | :--- | :--- |
| `GET` | `/api/files/{file_id}` | Get full file details, fields, tables, and review reasons |
| `GET` | `/api/files/{file_id}/page/{page_num}` | Fast 110 DPI JPEG page preview render (also `/pages/{page_num}`) |
| `PUT` | `/api/files/{file_id}/fields` | Save human edits to extracted fields and record corrections |
| `PATCH` | `/api/files/{file_id}/type` | Update document classification type |
| `PUT` / `POST` | `/api/files/{file_id}/tables` | Save edited table rows |
| `POST` | `/api/files/{file_id}/accept-all` | Accept all suggested field values |
| `POST` | `/api/files/{file_id}/unlock` | Unlock password-protected PDF with user-supplied password |
| `POST` | `/api/files/{file_id}/retry` | Retry processing a failed file |
| `POST` | `/api/files/{file_id}/reprocess` | Reprocess an individual file |
| `POST` | `/api/files/{file_id}/retry-pages` | Retry specific failed pages |
| `POST` | `/api/files/{file_id}/read-remaining` | Read remaining pages of a partially read file |
| `POST` | `/api/files/{file_id}/regions/{region_id}/reclassify` | Reclassify a specific document region |
| `POST` | `/api/files/{file_id}/promote-detail` | Promote a detail item into primary fields |
| `POST` | `/api/files/{file_id}/accept-split` | Accept detected multi-document page split |
| `GET` | `/api/batches/{batch_id}/personal-details` | List aggregated PII items by document and by individual |
| `POST` | `/api/files/{file_id}/personal-details/mark` | Mark/unmark a field as personal information |
| `POST` | `/api/files/{file_id}/personal-details/add` | Manually add a personal information item |
| `PUT` | `/api/files/{file_id}/personal-details/{override_id}` | Edit a personal information item |
| `DELETE` | `/api/files/{file_id}/personal-details/{override_id}` | Exclude/remove a personal information item |
| `GET` | `/api/label-suggestions` | Fetch normalized label suggestions from `LearnedRegistry` |
| `GET` | `/api/corrections/export` | Export human field corrections |
| `GET` | `/api/personal-corrections/export` | Export personal info correction logs |
| `GET` | `/api/account/export` | Export user account data |

---

## 5. Semantic Categories (`routes_documents.py`)

| Method | Path | Description |
| :--- | :--- | :--- |
| `GET` | `/api/batches/{batch_id}/categories` | Get/compute semantic document clusters for a batch |
| `POST` | `/api/batches/{batch_id}/categories/rename` | Rename a discovered category cluster |
| `POST` | `/api/batches/{batch_id}/categories/merge` | Merge multiple clusters into one |
| `POST` | `/api/batches/{batch_id}/categories/split` | Split documents out of a cluster |

---

## 6. Encrypted PDF Send, Email Verification & Admin (`routes_documents.py`)

| Method | Path | Description |
| :--- | :--- | :--- |
| `POST` | `/api/email/verify` | Verify recipient email (MX check, typo detection, disposable check, 24h cached API check) |
| `POST` | `/api/batches/{batch_id}/send-confirm-code` | Send 6-digit single-use confirmation code to recipient (if enabled) |
| `POST` | `/api/batches/{batch_id}/send-personal-pdf` | Generate in-memory AES-256 encrypted PDF of current batch PII and email via SMTP |
| `GET` | `/api/batches/{batch_id}/send-audits` | List send audit entries for a batch (passwords never stored) |
| `POST` | `/api/webhooks/email-status` | Receive signed delivery/bounce/complaint webhooks (`EMAIL_WEBHOOK_SECRET`) |
| `GET` | `/api/retention` | Read current retention policy |
| `PUT` | `/api/admin/retention` | Set global retention days (admin only) |
| `POST` | `/api/admin/retention/sweep` | Manually trigger retention expiry and warning sweep (admin only) |
| `GET` | `/api/admin/system-health` | Disk, memory, and email provider diagnostic status (admin only) |
| `POST` | `/api/admin/backups/run` | Trigger encrypted database + storage backup (admin only) |
| `POST` | `/api/admin/backups/restore` | Restore from an encrypted backup archive (admin only) |
