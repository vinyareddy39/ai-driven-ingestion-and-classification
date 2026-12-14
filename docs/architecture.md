# System Architecture & Database Schema

## 1. High-Level Architecture

The **AI-Driven Document Ingestion & Classification System** is a full-stack Enterprise Content Management (ECM) and Intelligent Document Processing (IDP) platform built with a React/TypeScript single-page application (`frontend/`) and a FastAPI/Python backend (`backend/`).

```mermaid
flowchart TB
    User["User Browser (GitHub Pages / Vercel / Local Vite)"]

    subgraph Frontend["Frontend (React 19 + TypeScript + Vite)"]
        AuthUI["Sign-In / Register / Google OAuth"]
        UploadUI["Drag-and-Drop / Folder Upload (28 types, max 500 files / 500 MB)"]
        ResultsUI["Batch Results / Categories / Personal Info"]
        ReviewUI["Side-by-Side Viewer & Human-in-the-Loop Editor"]
        SendUI["Send Encrypted PII PDF Modal + Email Verification"]
    end

    subgraph Edge["Production Edge (Oracle Cloud VM 130.210.0.165)"]
        Nginx["Nginx Reverse Proxy (HTTPS / Let's Encrypt)"]
    end

    subgraph Backend["Backend (FastAPI + Uvicorn)"]
        AuthAPI["routes_auth.py (/api/register, /login, /auth/google)"]
        DocsAPI["routes_documents.py (/api/batches, /files, /send-personal-pdf, /admin/*)"]
        FastPath["async_provider_pool.py (Async Vision & Digital Fast Path)"]
        Pipeline["generalized_pipeline.py (Layout, Sanity, PII, Segmentation, Classify, Route)"]
        Retention["retention.py & backup_manager.py (Sweeps, Warnings, Encrypted Backups)"]
    end

    subgraph Data["Persistence & External Services"]
        PG["PostgreSQL (23 tables) / SQLite (local)"]
        Disk["Persistent Volume (/data/storage, /data/models, /data/categories)"]
        ExtAI["External AI Providers (Gemini / Groq, opt-in via ENABLE_EXTERNAL_AI)"]
        EmailSvc["SMTP (STARTTLS) + Email Verification API + Webhooks"]
        OffSite["Off-Server Encrypted Backup (S3 / Cloudflare R2 / Backblaze B2)"]
    end

    User --> Frontend
    Frontend -->|"HTTPS + Bearer JWT + GZip"| Nginx --> Backend
    AuthAPI --> PG
    DocsAPI --> FastPath
    DocsAPI --> Pipeline
    DocsAPI --> PG
    DocsAPI --> Disk
    FastPath -->|"When ENABLE_EXTERNAL_AI=true"| ExtAI
    DocsAPI --> EmailSvc
    Retention --> PG
    Retention --> OffSite
```

---

## 2. Two Execution Modes (Fast Path vs. Full Local ML Pipeline)

Because the production VM (`130.210.0.165`) runs on an Oracle Cloud Always Free `VM.Standard.E2.1.Micro` instance (~1 GB RAM total, ~498 MB available to the backend container), the codebase separates lightweight production dependencies (`backend/requirements-render.txt`) from the full local ML stack (`backend/requirements.txt`):

1. **Production Fast Path (`backend/app/core/async_provider_pool.py`)**:
   - Triggered for batches when `ENABLE_EXTERNAL_AI=true` and API keys (`GEMINI_API_KEY`, `GROQ_API_KEY`) are configured.
   - **Digital PDFs / Office / Text** (`extract_digital_text_async`): Extracts text rapidly with PyMuPDF (`fitz`) or specialized parsers (`python-docx`, `openpyxl`, etc.) and calls Groq/Gemini text APIs, falling back locally on failure or rate limit.
   - **Scanned PDFs & Images** (`extract_fast_vision_async`): Renders pages and dispatches up to `MAX_VISION_WAVES=6` concurrent async vision calls to Gemini/Groq, with local Tesseract OCR fallback.
   - **Zero-crash rate-limit handling**: On HTTP 429 or transient errors, tasks use exponential backoff, cross-provider fallback (Gemini ↔ Groq ↔ local OCR/regex), and a retry endpoint (`POST /api/batches/{batch_id}/retry-rate-limited`).

2. **Generalized Local ML Pipeline (`backend/app/core/generalized_pipeline.py`)**:
   - Config-driven (`backend/config/pipeline.yaml`, `taxonomy.yaml`, `routing.yaml`, `detector_registry.yaml`) with zero hardcoded document rules.
   - **Layout Extraction** (`LayoutAwareExtractor`): Extracts text blocks, label-value pairs, tables, dates, headings, and page quality metrics; detects unreadable/blank pages (`< 15` words with no valid labelled fields or excessive noise) and routes them to `MANUAL_TRIAGE_QUEUE`.
   - **OCR Routing** (`IntelligentOCRRouter` in `ocr_router.py`): Evaluates primary OCR quality and selectively invokes Hugging Face TrOCR (`microsoft/trocr-base-printed` / `microsoft/trocr-base-handwritten`) when `OCR_FALLBACK_ENABLED=true` and `HF_TROCR_ENABLED=true`.
   - **Sanity Checks** (`sanity_checker.py`): Validates arithmetic totals and formats against `field_review_threshold` (`0.85`).
   - **PII & Sensitive Detection** (`ConfigDrivenSensitiveDetector` + `HybridPIIExtractor` in `pii_extractor.py`): Combines GLiNER NER (`urchade/gliner_multi_pii-v1`), Presidio/regex detectors (`_UNLABELED_EMAIL_RE`, `_UNLABELED_PAN_RE`, `_UNLABELED_SSN_RE`, `_UNLABELED_AADHAAR_RE`, `_UNLABELED_PHONE_RE`), deduplication, and person/role grouping.
   - **Multi-Page Segmentation**: Splits a single multi-page PDF into logical documents when consecutive pages change high-confidence document types (`>= 0.70`) or restart page numbering (`Page 1 of ...`).
   - **Holistic Classification** (`GeneralizedDocumentClassifier` in `document_classifier.py`): Combines trained TF-IDF + LogisticRegression with taxonomy keywords, negative keywords, and structural cues (`minimum_confidence: 0.45`, `ambiguity_margin: 0.12`, fallback `General document`).
   - **Semantic Clustering** (`category_discovery.py`): Groups batch documents using `BAAI/bge-small-en-v1.5` embeddings (when enabled) + TF-IDF keyphrase auto-naming, with rename/merge/split persistence in `data/categories/`.
   - **Config-Driven Routing**: Maps predicted document type + `is_restricted` flag to normal or restricted enterprise destinations and SLA hours from `routing.yaml`.

---

## 3. Database Schema (23 Tables)

Defined in `backend/app/models/db.py`:

| Table | Model Class | Purpose |
| :--- | :--- | :--- |
| `users` | `UserModel` | Accounts (`email`, `password_hash`, `role`, `google_sub`, `auth_provider`, `email_verified`, `disabled`) |
| `batches` | `BatchModel` | Upload batches (`user_id`, `status`, `retention_days`, `expires_at`, `warned_14d/7d/1d`, `last_sent_*`) |
| `batch_history` | `BatchHistoryModel` | Non-PII history retained after manual delete or expiry (`action_type`, `file_count`, `acted_at`) |
| `files` | `FileModel` | Per-file ingestion state (`stage`, `doc_type`, `confidence`, `needs_review`, `page_count`, `storage_path`) |
| `fields` | `FieldModel` | Extracted key-value fields (`label`, `value`, `confidence`, `needs_review`, `is_personal`, `verified`) |
| `corrections` | `CorrectionModel` | User edits to extracted fields/labels (`original_label`, `new_label`, `new_value`, `doc_type`) |
| `personal_overrides` | `PersonalOverrideModel` | User edits, additions, or exclusions for Personal Information items |
| `personal_correction_logs` | `PersonalCorrectionLogModel` | Audit log of personal detail edits for export and review |
| `ecm_documents` | `DocumentModel` | Enterprise ECM document records (`sha256`, `classifier_version`, `routing_destination`, `review_status`) |
| `stage_executions` | `StageExecutionModel` | Per-stage execution timings and status metrics |
| `audit_events` | `AuditEventModel` | Immutable security/auth/review/deletion audit trail |
| `review_tasks` | `ReviewTaskModel` | Human-in-the-loop review queue items (`PENDING`, `APPROVED`, `REJECTED`) |
| `config_history` | `ConfigHistoryModel` | Versioned snapshots of pipeline/threshold configuration changes |
| `pipeline_jobs` | `PipelineJobModel` | Background job tracking records |
| `downloads` | `DownloadModel` | Export archive tracking (`zip`/`csv`, expiration timestamps) |
| `multipart_uploads` | `MultipartUploadModel` | Chunked/presigned upload tracking |
| `notifications` | `NotificationModel` | In-app/system notifications and reminders |
| `system_settings` | `SystemSettingModel` | Persistent key-value settings (e.g., global retention days) |
| `send_audits` | `SendAuditModel` | Audit log for encrypted PDF email sends (no passwords stored) |
| `email_verifications` | `EmailVerificationModel` | 24-hour cached recipient email deliverability verification results |
| `email_webhook_events` | `EmailWebhookEventModel` | Signed delivery/bounce webhook events from mail provider |
| `recipient_confirm_codes` | `RecipientConfirmCodeModel` | Hashed single-use 6-digit recipient confirmation codes (10-min TTL) |

---

## 4. Security & Privacy Controls

- **Authentication**: Argon2/bcrypt password hashing, HS256 JWT tokens, brute-force lockout after 5 failed attempts (`routes_auth.py`), and Google Sign-In (`google.oauth2.id_token`) keyed by immutable `google_sub` (never auto-merged with password accounts).
- **Production Startup Gate**: `validate_production_safety()` in `settings.py` refuses startup in `APP_ENV=production` if `SECRET_KEY` is weak/default, `AUTH_ALLOW_ROLE_HEADER=true`, or `DATA_ENCRYPTION_KEY` is missing.
- **PII Protection**: Column/export masking helpers, in-memory AES-256 encrypted PDF generation (`personal_pdf.py`) where the user-supplied password is never stored, logged, or emailed, and non-PII `batch_history` preservation after expiry/deletion.
- **File Validation**: Magic-byte signature inspection (`file_type_support.py`) to reject renamed executables, scripts, macro-enabled files, encrypted/corrupt/empty files, and oversized batches (`> 500` files or `> 500 MB`).
