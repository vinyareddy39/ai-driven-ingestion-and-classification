# DATABASE.md

## 1. Engine & Initialization
- **Production:** PostgreSQL 15 (`ecm-postgres` Docker container on Azure `ecm-net` network).
- **Local / Test:** SQLite (`documents.db`).
- **Schema Management:** SQLAlchemy ORM in `backend/app/models/db.py`. `init_db()` runs `Base.metadata.create_all()` plus additive `ALTER TABLE ... ADD COLUMN` statements on startup.

## 2. Core Tables & Columns

### `users` (`UserModel`)
- `id` (`String(36)`, PK), `name` (`String(255)`), `email` (`String(255)`, indexed), `password_hash` (`String(255)`), `role` (`String(32)`, default `'uploader'`), `google_sub` (`String(255)`, unique, indexed), `auth_provider` (`String(32)`, default `'password'`), `email_verified` (`Boolean`), `allow_external_ai` (`Boolean`, nullable), `tour_state` (`Text`, JSON), `tips_seen` (`Text`, JSON), `created_at` (`DateTime(tz)`), `disabled` (`Boolean`).
- **Relationships:** 1-to-many `batches` (`BatchModel`), 1-to-many `corrections` (`CorrectionModel`).

### `batches` (`BatchModel`)
- `id` (`String(36)`, PK), `batch_id` (`String(64)`, indexed), `user_id` (`String(36)`, FK → `users.id` ON DELETE CASCADE, indexed), `name` (`String(255)`), `created_at` (`DateTime(tz)`), `retention_days` (`Integer`), `expires_at` (`DateTime(tz)`, indexed), `warned_14d` (`Boolean`).

### `files` (`FileModel`)
- `id` (`String(36)`, PK), `batch_id` (`String(36)`, FK → `batches.id` ON DELETE CASCADE, indexed), `original_name`, `relative_path`, `stored_path`, `sha256` (indexed), `cache_key` (indexed), `stage_timings` (`Text` JSON — stores `stage_breakdown_ms`, `page_read_info`, `personal_details_cache_v3`, `top_candidates`), `status`, `stage`, `error`, `check_reasons`, `doc_type`, `page_condition`, `duplicate_of`, `page_count`, `provider_name`, `model_name`, `is_fallback`, `prompt_version`, `pipeline_version`, `registry_version`, `document_summary`, `tags` (`Text` JSON), `raw_text_by_page` (`Text` JSON), `tables_data` (`Text` JSON), `regions_data` (`Text` JSON), `preview_data` (`LargeBinary`), `file_blob` (`LargeBinary`), `started_at`, `finished_at`, `created_at`.

### `fields` (`FieldModel`)
- `id` (`Integer`, PK), `file_id` (`String(36)`, FK → `files.id` ON DELETE CASCADE, indexed), `label`, `original_label`, `value` (`EncryptedText`), `original_value` (`EncryptedText`), `confidence` (`Float`), `source`, `position` (`Integer`), `page` (`Integer`), `bbox` (`Text` JSON), `is_sensitive` (`Boolean`), `detector_tag`, `is_edited` (`Boolean`), `meta_info` (`Text` JSON).

### `personal_overrides` (`PersonalOverrideModel`) & `personal_correction_logs` (`PersonalCorrectionLogModel`)
- `personal_overrides`: `id`, `file_id` (FK → `files.id`), `user_id` (FK → `users.id`), `category`, `label`, `value` (`EncryptedText`), `page`, `is_deleted`, `created_at`.
- `personal_correction_logs`: `id`, `user_id`, `file_id`, `action`, `field_label`, `old_value` (`EncryptedText`), `new_value` (`EncryptedText`), `created_at`.

### `send_audits` (`SendAuditModel`), `email_verifications`, `email_webhook_events`, `recipient_confirm_codes`
- `send_audits`: `id`, `batch_id` (FK), `user_id` (FK), `recipient_email`, `status`, `sent_at`, `error` (never stores the PDF password).
- `recipient_confirm_codes`: `id`, `send_audit_id`, `code_hash`, `expires_at`, `verified`.

### Other Tables (`db.py`)
- `batch_history` (anonymized metrics after batch deletion), `system_settings`, `corrections` (per-user label/type learning), `ecm_documents`, `stage_executions`, `audit_events`, `review_tasks`, `config_history`, `pipeline_jobs`, `downloads`, `multipart_uploads`, `notifications`.

## 3. Personal Data Storage & Masking
- **At Rest:** `EncryptedText` TypeDecorator in `db.py` encrypts `fields.value`, `fields.original_value`, `personal_overrides.value`, and `personal_correction_logs` when `ENCRYPTION_KEY` is configured. **KNOWN ISSUE:** `ENCRYPTION_KEY` is currently **not set** in Azure `~/backend.env`, so `EncryptedText` falls back to plaintext (`UNCONFIRMED` if `ENCRYPTION_KEY` is set on Render). `files.raw_text_by_page` and `files.stage_timings` (`personal_details_cache_v3`) also store plaintext text/values.
- **In UI / Exports:** `personal_details.py` masks sensitive values (`masked_value`) until the user clicks **Reveal** (audited via `/documents/{id}/pii/reveal` in v1 or client-side toggle in SPA).

## 4. Backups & Restore
- Endpoints `/admin/backups/run` and `/admin/backups/restore` exist in `routes_documents.py`.
- **KNOWN ISSUE:** On Azure (`ecm-postgres`), **no automated off-server backup schedule or tested restore** is currently configured.
