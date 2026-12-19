# ARCHITECTURE.md

## 1. Stack Overview
- **Frontend:** React 19 + TypeScript + Vite (`C:\ml\frontend`), hosted on **Vercel** (`https://ai-driven-ingestion-and-classificat.vercel.app`). `vercel.json` proxies `/api/*` to `https://api.vinyadocreader.dpdns.org/api/$1`.
- **Backend:** FastAPI + Uvicorn + SQLAlchemy (`C:\ml\backend`), running in Docker (`ecm-backend`, Python 3.11-slim, `requirements-render.txt`) on an **Azure VM** (`Standard_B2ls_v2`, 2 vCPUs, 3.8 GiB RAM, 4.0 GiB swap) behind **Cloudflare Tunnel** (`api.vinyadocreader.dpdns.org` → `127.0.0.1:8000`).
- **Database:** PostgreSQL 15 (`ecm-postgres` container on Azure `ecm-net` Docker network) for production; SQLite supported locally.
- **Document Reading & OCR:** `PyMuPDF` (`fitz`, **KNOWN ISSUE: AGPL-3.0 license**), `pypdf` (BSD-3-Clause), `python-docx`, `openpyxl`, `pytesseract` (Apache-2.0), `rapidocr-onnxruntime` (Apache-2.0), `opencv-python-headless`, `scikit-learn`.

## 2. Folder Structure
- `frontend/src/App.tsx`: Main SPA (Auth, Upload, Reading, Results, Check & Edit, Past Uploads, Personal Info modal, Send modal, Settings).
- `frontend/src/components/OnboardingAndPrivacy.tsx`: Guided tour, one-time tips, privacy choice modal, and settings modal.
- `frontend/src/api/client.ts`: HTTP client (`API_BASE = '/api'` by default).
- `backend/app/api/`: `app.py` (FastAPI factory, CORS, GZip, startup recovery/retention), `routes_auth.py`, `routes_documents.py`, `routes_v1.py`, `routes_ingest.py`, `routes_prescriptions.py`, `routes_reprocess.py`, `routes_review.py`.
- `backend/app/core/`: `page_cascade.py`, `layout_extractor.py`, `generalized_pipeline.py`, `preprocessing.py`, `personal_details.py`, `privacy.py`, `providers.py`, `jwt_auth.py`, `retention.py`, `settings.py`.
- `backend/app/models/db.py`: SQLAlchemy ORM models and `init_db()` auto-migration.
- `backend/app/adapters/`: `virus.py`, `ocr.py`, `storage.py`, `queue.py`.

## 3. Data Flow (Upload to Export)
1. **Sign-in:** Password (`/register`, `/login`) or Google Sign-In (`/auth/google`) issues a JWT (`access_token` cookie + Bearer token).
2. **Upload:** Frontend creates a batch (`POST /api/batches`), streams files in chunks (`POST /api/batches/{id}/files`, max 500 files / 500 MB), and starts processing (`POST /api/batches/{id}/start`).
3. **Processing Cascade:**
   - Digital PDFs/DOCX/XLSX/TXT use native text extraction (`pymupdf_digital` / `python-docx` / `openpyxl`).
   - Images/scanned PDFs run `load_image_bgr()` (composites alpha onto white, applies EXIF orientation) → `preprocess_image()` (0°/90°/180°/270° orientation + skew/noise) → `_run_page_ocr_with_fallback()` (`skipped_blank` → `Tesseract` → escalate to `RapidOCR` if short/low-conf/table/form).
   - Results (`raw_text_by_page`, `fields`, `tables_data`, `page_read_info`, `stage_timings`) are saved in PostgreSQL.
4. **Review & Export:** Users inspect/edit fields in Check & Edit, reveal masked PII in Personal Information, download CSV/JSON/ZIP (`/batches/{id}/download`, `/account/export`), or email a password-protected PDF (`/batches/{id}/send-personal-pdf`).

## 4. Authentication, Roles & Security Boundaries
- **Roles:** `uploader` (default), `reviewer`, `admin`.
- **Token Storage:** `localStorage.getItem('token')` on frontend + `HttpOnly; SameSite=Lax` cookie set by backend. **KNOWN ISSUE:** Storing JWT in `localStorage` exposes it to any XSS payload.
- **CORS (`app.py`):** **KNOWN ISSUE:** `allow_origin_regex` allows all `*.vercel.app`, `*.trycloudflare.com`, `*.pages.dev`, and `*.onrender.com` origins with `allow_credentials=True`.
- **Security Headers:** **KNOWN ISSUE:** No `Content-Security-Policy`, `X-Frame-Options`, `X-Content-Type-Options`, or `Referrer-Policy` middleware is configured in `app.py`.
- **Privacy Guard (`privacy.py`):** Per-user `allow_external_ai` (`True`/`False`/`None`) bound via `ContextVar` in worker threads (`routes_documents.py`). When `ENABLE_EXTERNAL_AI=false` or `allow_external_ai=False`, no document content is sent to outside AI services.

## 5. Outside Services & Data Sent
- **Google Identity Services:** Receives/verifies Google ID tokens (`GOOGLE_CLIENT_ID`) during Google Sign-In / Link Google. No document content sent.
- **Gemini / Groq / Hugging Face Inference API:** **Currently OFF on Azure** (`ENABLE_EXTERNAL_AI=false`). When enabled on a server *and* approved by the user (`allow_external_ai=True`), page text or page images are sent for classification/extraction/OCR.
- **Email / SMTP & Abstract Email Validation:** Used only when the user triggers **Send Personal Information PDF** or email verification. Sends recipient email address (not document content to validation API; encrypted PDF to recipient via SMTP).
- **Virus Scanner (`virus.py`):** **KNOWN ISSUE:** Defaults to `MockVirusScanner` (checks only EICAR string); `ClamAVScanner` silently falls back to `MockVirusScanner` if ClamAV is unreachable.

## 6. Environment Variables (Names Only)
- **Active on Azure (`~/backend.env`):** `DATABASE_URL`, `JWT_SECRET`, `BATCH_WORKERS`, `GOOGLE_CLIENT_ID`, `STORAGE_DIR`, `ENABLE_EXTERNAL_AI`, `FAST_EXTERNAL_VISION`.
- **Optional / Supported in `settings.py`:** `ENVIRONMENT`, `LOG_LEVEL`, `STORAGE_BACKEND`, `ALLOW_LOCAL_STORAGE`, `QUEUE_BACKEND`, `SEARCH_BACKEND`, `VIRUS_SCANNER_BACKEND`, `ECM_ADAPTER_BACKEND`, `MAX_UPLOAD_MB`, `MAX_BATCH_MB`, `MAX_FILES_PER_BATCH`, `GEMINI_API_KEY`, `GEMINI_MODEL`, `GROQ_API_KEY`, `GROQ_MODEL`, `HF_TOKEN`, `HF_OCR_ENABLED`, `HF_TROCR_ENABLED`, `ENCRYPTION_KEY`, `CORS_ORIGINS`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS`.
- **Frontend (`frontend/.env` / Vercel):** `VITE_API_URL`, `VITE_GOOGLE_CLIENT_ID`.
