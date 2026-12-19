# API.md

All endpoints are served under `/api` via Vercel rewrite (`https://api.vinyadocreader.dpdns.org/api/...`).

## 1. Health & System
- `GET /health`, `GET /api/health` — Public. Returns `{"status":"READY","database":"CONNECTED","service":"ecm-backend"}`.
- `GET /health/workers`, `GET /api/health/workers` — Public/Monitoring. Returns worker status.
- `GET /taxonomy/types`, `GET /api/taxonomy/types` — Public/Auth. Returns supported document types.

## 2. Authentication & Onboarding (`routes_auth.py`)
- `POST /register` — Public. Body: `{name, email, password}`. Validates password strength; hashes with bcrypt/argon2.
- `POST /login` — Public. Body: `{email, password}`. Rate-limited failed attempts; sets `access_token` cookie; returns `{token, user}`.
- `POST /auth/google` — Public. Body: `{credential, nonce}`. Verifies Google ID token against `GOOGLE_CLIENT_ID`; keys account by `google_sub`.
- `POST /auth/link-google` — Auth (`get_current_user`). Verifies current password + Google ID token; links `google_sub`.
- `POST /logout` — Public/Auth. Clears `access_token` cookie.
- `GET /me` — Auth (`get_current_user`). Returns serialized user (`id`, `name`, `email`, `role`, `auth_provider`, `google_linked`, `allow_external_ai`, `tour_state`, `tips_seen`).
- `PUT /me/privacy` — Auth. Body: `{allow_external_ai: bool}`. Persists per-user outside-AI choice.
- `PUT /me/onboarding` — Auth. Body: `{tour_name, tour_version, tour_status, tip_key, reset_tips}`. Persists tour/tip state.

## 3. Batches, Upload & Processing (`routes_documents.py`)
- `POST /batches` — Auth. Creates batch (`batch_name`).
- `POST /batches/{batch_id}/files` — Auth (owner checked). Multipart upload; checks file size (50 MB/file, 500 MB/batch, 500 files/batch), magic bytes, ZIP extraction, and `get_virus_scanner().scan()`.
- `POST /batches/{batch_id}/presign` & `POST /batches/{batch_id}/files/complete` — Auth (owner checked). S3 presigned upload path when `STORAGE_BACKEND=s3`.
- `POST /batches/{batch_id}/start` — Auth (owner checked). Dispatches files to background worker pool.
- `GET /batches` — Auth. Lists current user's batches.
- `GET /batches/{batch_id}` — Auth (owner checked). Returns batch status, files, `page_read_info`, fields, and `raw_text_by_page`.
- `DELETE /batches/{batch_id}` & `DELETE /batches` — Auth (owner checked). Deletes batch(es) and records anonymized `batch_history`.
- `POST /batches/{batch_id}/extend` — Auth (owner checked). Extends retention expiry.

## 4. Document Review, Reprocessing & Exports (`routes_documents.py`)
- `GET /files/{file_id}` — Auth (owner checked). Returns single file details.
- `GET /files/{file_id}/page/{page_num}` — Auth (owner checked). Renders page image preview.
- `PUT /files/{file_id}/fields` — Auth (owner checked). Saves edited fields & marks reviewed.
- `PATCH /files/{file_id}/type` — Auth (owner checked). Updates `doc_type` and records correction.
- `PUT /files/{file_id}/tables` — Auth (owner checked). Saves edited table cells.
- `POST /files/{file_id}/accept-all`, `/promote-detail`, `/accept-split`, `/unlock` — Auth (owner checked).
- `POST /batches/{batch_id}/bulk-verify-clean` — Auth (owner checked). Marks clean files verified.
- `POST /files/{file_id}/retry`, `/retry-pages`, `/read-remaining`, `/reprocess` — Auth (owner checked). Re-runs OCR/pipeline.
- `GET /batches/{batch_id}/personal-details` — Auth (owner checked). Returns masked/grouped personal information.
- `POST /files/{file_id}/personal-details/mark`, `/add`, `PUT/DELETE .../personal-details/{override_id}` — Auth (owner checked).
- `POST /batches/{batch_id}/send-confirm-code` & `POST /batches/{batch_id}/send-personal-pdf` — Auth (owner checked). Sends password-protected PDF via email without storing the password.
- `GET /batches/{batch_id}/download` — Auth (owner checked). Streams ZIP/CSV/JSON export.
- `GET /account/export` — Auth. Exports all user batches/documents/fields as ZIP (JSON + CSV).
- `GET /corrections/export` & `GET /personal-corrections/export` — Auth. Exports user corrections.

## 5. Admin & v1 Enterprise Endpoints (`routes_documents.py`, `routes_v1.py`)
- `GET/PUT /admin/retention`, `POST /admin/retention/sweep`, `GET /admin/system-health`, `POST /admin/backups/run`, `POST /admin/backups/restore` — Admin role (`require_role("admin")`).
- `/api/v1/*` (`routes_v1.py`): Enterprise endpoints for review queue, multipart uploads, PII reveal audit (`/documents/{id}/pii/reveal`), notifications, and config history (`UNCONFIRMED` end-to-end coverage in SPA, as SPA uses `/api/*` routes).
