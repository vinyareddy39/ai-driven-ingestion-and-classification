# Interview Preparation Guide — AI-Driven Document Ingestion, Classification & Routing System

> **How to use this guide:** Every fact in this document was verified directly from your codebase (`C:\ml`). Where a requested item (such as Supabase Row-Level Security or a `render.yaml` file) does not exist in your code, this guide explicitly says **"not found in the code"** so you never accidentally claim something an interviewer could disprove by opening your repository.

---

## 1. PROJECT OVERVIEW

### The Problem Statement (in Plain Words)
Every business, hospital, bank, and office receives huge piles of mixed files every day: digital PDFs, blurry phone photos of receipts, sideways scans, Word documents, Excel sheets, emails, and ZIP folders. Today, someone has to open each file one by one, type the details into a form, spot sensitive personal information (like phone numbers, Aadhaar, PAN, or bank accounts) so it does not leak, and sort each file into the right folder. Doing this manually is slow, repetitive, and causes human typing errors.

### Target Users & Main Features
- **Target users:** Operations teams, back-office clerks, compliance/review staff, and administrators who process batches of mixed documents.
- **Main features implemented in the app:**
  1. **Bulk Upload (up to 500 files / 500 MB per batch):** Accepts 28 file extensions (PDF, PNG, JPG, TIFF, HEIC, DOCX, XLSX, CSV, TXT, EML, ZIP, etc.), automatically unpacks ZIP archives, and checks **magic bytes** *(the first few hidden bytes of a file that prove its true format, even if someone renames `virus.exe` to `invoice.pdf`)*.
  2. **Smart Reading Cascade (Local-First):** Reads digital PDFs/Word/Excel directly, and cleans/rotates/deskews/OCRs scanned images (`Tesseract` → escalates to `RapidOCR` when noisy, dark-mode, or low-confidence).
  3. **Automatic Classification ("Segregation"):** Groups uploaded files by document type (e.g., Invoice, Receipt, Bank Statement, Purchase Order, Meeting Notes) with confidence scores and flags low-confidence files as **Review Needed**.
  4. **Personal Information (PII) Protection:** Detects sensitive fields (phones, emails, PAN, Aadhaar, accounts), masks them in the UI until **Reveal** is clicked, and lets users export or email an **AES-256** password-protected PDF.
  5. **Human-in-the-Loop Review ("Check & Edit"):** Side-by-side document preview + extracted fields so a human can fix mistakes, mark reviewed, and save corrections.
  6. **Privacy Mode & Onboarding:** Per-user **Server-only** vs **Allow outside AI** setting (`ENABLE_EXTERNAL_AI=false` on the live server), plus a one-time guided tour and contextual tips.

### 30-Second Elevator Pitch
> "I built an Intelligent Document Processing web app using React, FastAPI, PostgreSQL, and a local OCR cascade. Users can drop up to 500 mixed files—PDFs, blurry or rotated photos, dark-mode screenshots, Word, Excel, or ZIPs—and the backend validates their real file headers, reads them locally without leaking private data, extracts fields and tables, flags sensitive personal information, and groups files by type with a side-by-side human review screen."

### 2-Minute Detailed Explanation
> "The problem I wanted to solve is that real-world offices don't receive neat, uniform files—they get mixed batches of digital PDFs, tilted phone photos, noisy scans, spreadsheets, and ZIPs. My app automates the full pipeline from upload to verified export.
> On the frontend, built with React 19 and TypeScript on Vercel, I also added instant local preview rendering using browser `Blob` URLs and `pdfjs-dist` so users see PDFs and images in under a second while the server reads them.
> On the backend, built with FastAPI and SQLAlchemy running in Docker on an Azure VM behind a Cloudflare Tunnel, incoming files go through magic-byte validation and a cost-aware reading cascade. Digital files like digital PDFs, DOCX, and XLSX are read directly in milliseconds. Visual pages go through OpenCV preprocessing—auto-rotating 0/90/180/270 degrees, deskewing, inverting dark-mode screenshots, and sharpening blur—then run fast Tesseract OCR and automatically escalate to RapidOCR (PP-OCRv4 on ONNX) whenever quality is low.
> After reading, the system extracts key-value pairs and tables, detects personal information, classifies the document type using TF-IDF + Logistic Regression and taxonomy rules, and sends anything uncertain to a side-by-side 'Check and Edit' review screen. Everything is isolated per user with JWT authentication, bcrypt password hashing, optional Google Sign-In, and AES-256 encrypted PDF export."

---

## 2. TECH STACK

| Layer | Technology in Code | Why It Was Chosen | Alternatives & Trade-offs |
| :--- | :--- | :--- | :--- |
| **Frontend UI** | **React 19 + TypeScript + Vite 8 + Tailwind CSS** (`frontend/package.json`) | Fast hot-reload dev server (`Vite`), strict type safety (`TypeScript`), component reuse, and huge ecosystem. | **Next.js** (SSR not needed for an auth-gated dashboard SPA), **Vue/Svelte** (smaller ecosystem). |
| **Browser PDF Preview** | **`pdfjs-dist`** (`frontend/src/utils/localPreview.ts`) | Renders PDF pages directly on a `<canvas>` in the browser in ~400 ms without waiting for the server. | Server-only PNG rendering (adds network latency on every page click). |
| **Backend API** | **Python 3.11 + FastAPI + Uvicorn + Pydantic v2** | Async-ready, automatic OpenAPI docs, fast request validation via Pydantic, and native Python compatibility with OpenCV/OCR/ML libraries. | **Node.js/Express** (poor native OCR/OpenCV ecosystem), **Django** (heavier than needed for an API-first backend). |
| **Database & ORM** | **PostgreSQL 15/16 (prod) / SQLite (local) + SQLAlchemy 2.0** (`backend/app/models/db.py`) | Relational foreign keys (`User -> Batch -> File -> Field`), ACID transactions, and SQLite zero-setup for local dev/tests. | **MongoDB** (weaker relational integrity for batch/file/override joins). |
| **Digital Parsers** | **PyMuPDF (`fitz`), `pypdf`, `python-docx`, `openpyxl`** | Reads digital PDFs, Word, and Excel directly at ~100% accuracy in milliseconds without OCR. | Running OCR on everything (10x slower and introduces character typos). *(Note: PyMuPDF uses AGPL-3.0, a known licensing trade-off vs `pypdf` BSD-3-Clause.)* |
| **Image & OCR** | **OpenCV (`opencv-python-headless`), `pytesseract`, `rapidocr-onnxruntime`** (`backend/requirements-render.txt`) | Lightweight CPU-only stack that fits inside a 3.8 GiB RAM VM without PyTorch (~150 MB vs ~2+ GB for PyTorch/Paddle). | **Local PyTorch TrOCR / PaddleOCR / VLMs** (more accurate on handwriting, but exceeds 4 GB RAM). |
| **Classification & ML** | **Scikit-Learn (`TF-IDF + LogisticRegression`) + YAML Taxonomy** (`backend/config/taxonomy.yaml`) | Fast, explainable, CPU-friendly document type classification with zero GPU cost. | **Fine-tuned BERT/DeBERTa** (much heavier RAM and latency on CPU). |
| **Security & Crypto** | **bcrypt, HS256 JWT (`jwt_auth.py`), `google-auth`, `cryptography` (Fernet), PyMuPDF AES-256 PDF** | Standard password salting/hashing, stateless/cookie auth, OAuth ID token verification, column encryption, and encrypted PDF sharing. | Session-only Redis store (adds another required service). |
| **Optional Cloud AI** | **Gemini, Groq, Hugging Face Inference** (`providers.py`, `personal_details.py`) | Code supports them behind `ENABLE_EXTERNAL_AI` + per-user privacy toggle, currently turned **OFF** (`false`) on Azure for strict data privacy. | Keeping them ON speeds up messy layout structuring, at the cost of sending text/images outside your server. |

---

## 3. ARCHITECTURE

### Folder Structure Explained (Key Files)
- **Root:**
  - `vercel.json`: Tells Vercel how to build `frontend/` and rewrites `/api/*` requests to `https://api.vinyadocreader.dpdns.org/api/$1`.
  - `Dockerfile`: Builds the Python 3.11-slim backend container (`ecm-backend`) with `tesseract-ocr`, `poppler-utils`, `libpq-dev`, and `backend/requirements-render.txt`.
  - `ARCHITECTURE.md`, `DATABASE.md`, `API.md`, `PRD.md`, `AGENTS.md`: System documentation and coding safety rules.
- **Frontend (`frontend/src/`):**
  - `App.tsx`: Single-page app managing the 5-step flow (`1 Sign in`, `2 Upload`, `3 Reading`, `4 Results`, `5 Check and edit`), `Past uploads`, `Personal Information` modal, and `Send` modal.
  - `api/client.ts`: Typed HTTP wrapper (`fetch` with `Bearer` token + `credentials: 'include'`) and TypeScript interfaces.
  - `components/OnboardingAndPrivacy.tsx`: Guided tour overlay, one-time tips, first-time privacy modal (`Server-only` vs `Allow outside AI`), and Settings modal.
  - `utils/localPreview.ts`: Instant local image/PDF preview cache and JPEG thumbnail generator.
- **Backend API (`backend/app/api/`):**
  - `app.py`: FastAPI factory (`create_app()`), CORS, GZip, security headers (`X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`), startup recovery for interrupted jobs, and hourly retention cleanup thread.
  - `routes_auth.py`: `/api/register`, `/api/login` (with brute-force lockout), `/api/auth/google`, `/api/auth/link-google`, `/api/me`, `/api/me/privacy`, `/api/me/onboarding`.
  - `routes_documents.py`: Core batch lifecycle, upload + magic-byte/ZIP checks, worker dispatch, `Check & Edit` saves, personal info masking/overrides, AES-256 PDF email send, and ZIP/CSV/JSON downloads.
  - `routes_v1.py`, `routes_ingest.py`, `routes_review.py`, `routes_reprocess.py`, `routes_observability.py`, `routes_prescriptions.py`: Additional/enterprise routers (note: `app.py` currently mounts only `auth_router` and `documents_router`).
- **Backend Core (`backend/app/core/`):**
  - `preprocessing.py`: `load_image_bgr()` (EXIF + alpha-on-white), `assess_page_quality()`, `detect_orientation_angle()`, `deskew_and_rescale()`, dark-mode auto-inversion, and blur unsharp-masking.
  - `layout_extractor.py`: Universal reader (`PyMuPDF` text layer + `_run_page_ocr_with_fallback` Tesseract→RapidOCR cascade + table detection + table-to-field fallback).
  - `page_cascade.py`: Classifies visual page kinds (`printed_scan`, `table`, `form`, `photograph`, `handwriting`, `blank`).
  - `personal_details.py` & `sensitivity.py` & `validators.py`: Extracts/masks personal info and validates Aadhaar (Verhoeff), PAN, GSTIN, IFSC, and credit cards (Luhn).
  - `privacy.py`: `ContextVar`-based `is_external_ai_allowed()` guard enforced across worker threads.
  - `jwt_auth.py`: Custom HS256 JWT encode/decode using `hmac.new(..., hashlib.sha256)` + `bcrypt` hashing + `get_current_user`.
- **Database & Adapters (`backend/app/models/`, `backend/app/adapters/`):**
  - `models/db.py`: 23 SQLAlchemy ORM models, `EncryptedText` Fernet TypeDecorator, and `init_db()` additive migrations.
  - `adapters/virus.py`: Pluggable scanner interface (`MockVirusScanner` checks EICAR test string by default; `ClamAVScanner` optional).

### System Architecture Diagram

```mermaid
flowchart LR
    User["User Browser"] -->|HTTPS| Vercel["Vercel CDN (React 19 + Vite SPA)"]
    Vercel -->|"/api/* rewrite"| CF["Cloudflare Tunnel (api.vinyadocreader.dpdns.org)"]
    CF -->|"127.0.0.1:8000"| API["FastAPI Backend (Docker: ecm-backend on Azure VM)"]
    API -->|"SQLAlchemy"| DB[("PostgreSQL 15 (Docker: ecm-postgres)")]
    API -->|"Local Read & OCR"| OCR["PyMuPDF + OpenCV + Tesseract + RapidOCR"]
    API -->|"Verify ID Token"| Google["Google Identity Services"]
    API -->|"Optional / OFF by default"| ExtAI["Gemini / Groq / HF (ENABLE_EXTERNAL_AI=false)"]
    API -->|"Optional Send PDF"| SMTP["SMTP Mail Server"]
```

### Step-by-Step Flow of 3 Key User Actions

1. **Action 1: Uploading & Reading a Mixed Batch**
   - **Click:** User drops 5 files (e.g., PDF + dark-mode PNG + ZIP) in `App.tsx` and clicks **Start reading**.
   - **Frontend:** `localPreview.ts` caches local `File` objects for instant preview; `client.ts` calls `POST /api/batches`, uploads files via `POST /api/batches/{id}/files`, then calls `POST /api/batches/{id}/start`.
   - **Backend:** `routes_documents.py` verifies JWT ownership, checks size/count limits, validates magic bytes (`file_type_support.py`), unpacks ZIP safely (checking compression ratio against ZIP bombs), scans with `get_virus_scanner()`, saves `FileModel` rows (`status='Queued'`), and spawns background worker threads bound to `external_ai_scope(user.allow_external_ai)`.
   - **Pipeline & DB:** Worker reads digital text or runs `preprocessing.py` → `layout_extractor.py` → `personal_details.py` → classifier, writes `fields`, `tables_data`, `raw_text_by_page`, and `page_read_info` to PostgreSQL, and sets `status='Ready'` or `'Needs Review'`.
   - **UI:** Frontend polls `GET /api/batches/{id}` and updates **3 Reading** → **4 Results** grouped by document type.

2. **Action 2: Reviewing & Saving an Edit in "Check and Edit"**
   - **Click:** User clicks **View & edit**, inspects the side-by-side preview (rendered locally via `pdfjs-dist` or blob URL, or fetched from `GET /api/files/{id}/page/1`), edits a field value, and clicks **Save changes**.
   - **Backend:** `PUT /api/files/{id}/fields` checks `BatchModel.user_id == user.id`, updates `FieldModel` rows (marking `is_edited=True`), stores a `CorrectionModel` / `PersonalCorrectionLogModel` entry so future batches learn the label preference, and commits to PostgreSQL.
   - **UI:** Updates the badge to **Reviewed** and syncs the batch state.

3. **Action 3: Sending a Password-Protected Personal Information PDF**
   - **Click:** User opens **View Personal Information**, enters a recipient email and a PDF password, and clicks **Send**.
   - **Backend:** `POST /api/batches/{id}/send-personal-pdf` checks batch ownership, builds an in-memory PDF via `personal_pdf.py` encrypted with **AES-256** using the user-supplied password, sends it via TLS SMTP, and writes a `SendAuditModel` row (**without ever storing or logging the PDF password**).
   - **UI:** Displays delivery status and closes the modal on success.

---

## 4. DATABASE AND AUTH

### Schema Overview (`backend/app/models/db.py`)
Your database has **23 SQLAlchemy tables**. The core hierarchy is:
- `users` (`UserModel`): `id` (UUID PK), `name`, `email`, `password_hash`, `role` (`uploader` / `reviewer` / `admin`), `google_sub` (unique), `auth_provider` (`password` or `google`), `allow_external_ai` (nullable Boolean), `tour_state` (JSON), `tips_seen` (JSON), `created_at`, `disabled`.
- `batches` (`BatchModel`): `id` (PK), `batch_id`, `user_id` (FK → `users.id` ON DELETE CASCADE), `name`, `created_at`, `retention_days`, `expires_at`.
- `files` (`FileModel`): `id` (PK), `batch_id` (FK → `batches.id` ON DELETE CASCADE), `original_name`, `relative_path`, `stored_path`, `sha256`, `status`, `doc_type`, `page_condition`, `page_count`, `provider_name`, `raw_text_by_page` (JSON), `tables_data` (JSON), `stage_timings` (JSON), `preview_data` (`LargeBinary`), `file_blob` (`LargeBinary`).
- `fields` (`FieldModel`): `id` (Int PK), `file_id` (FK → `files.id` ON DELETE CASCADE), `label`, `value` (`EncryptedText`), `original_value` (`EncryptedText`), `confidence`, `source`, `page`, `bbox` (JSON), `is_sensitive`, `detector_tag`, `is_edited`.
- `personal_overrides` & `personal_correction_logs`: Store user-added/edited/deleted personal info overrides (`EncryptedText`) and audit trail.
- `send_audits` & `recipient_confirm_codes`: Audit email sends (never storing passwords).
- Supporting tables: `batch_history` (anonymized metrics kept after deletion), `corrections`, `audit_events`, `system_settings`, `ecm_documents`, `stage_executions`, `review_tasks`, `config_history`, `pipeline_jobs`, `downloads`, `multipart_uploads`, `notifications`, `email_verifications`, `email_webhook_events`.

### How Authentication Works
1. **Password Sign-Up (`POST /api/register`):** Validates name, email regex, and password length (`>= 6`), hashes password with `bcrypt.gensalt(rounds=10)` (`jwt_auth.py`), and stores `UserModel`.
2. **Password Login (`POST /api/login`):** Checks rate-limit/lockout on failed attempts, verifies password with `bcrypt.checkpw`, creates an **HS256 JWT** *(JSON Web Token: a signed 3-part string `header.payload.signature`)* valid for 7 days, sets an `HttpOnly; SameSite=Lax` `access_token` cookie, and also returns `{token, user}` in JSON (stored in `localStorage` by `App.tsx`).
3. **Google Sign-In (`POST /api/auth/google`):** Verifies the Google ID token against `GOOGLE_CLIENT_ID` using `google-auth`, looks up or creates a user keyed by `google_sub` (Google's immutable subject ID), and issues the same HS256 JWT.

### Supabase Specifics
- **Row-Level Security (RLS), Policies, Supabase Storage, Client Keys vs Service-Role Keys:** **Not found in the code.**
- **Why (important to explain clearly in an interview):** Your codebase does **not** use the Supabase JS/Python client SDK (`supabase-js` / `supabase-py`). Even when connecting to a Supabase-hosted Postgres URL, your backend connects strictly as a standard **PostgreSQL** database via SQLAlchemy (`DATABASE_URL`), and **per-user data isolation is enforced in FastAPI Python routes** (`BatchModel.user_id == user.id`) rather than Postgres RLS policies. Files are stored on disk/DB (`STORAGE_BACKEND=local` or optional S3 via `boto3`), not Supabase Storage buckets.

---

## 5. DEPLOYMENT (Vercel, Render, Supabase, Azure)

- **Where each part runs today:**
  - **Frontend:** **Vercel** (`https://ai-driven-ingestion-and-classificat.vercel.app`), built from `frontend/` using `vercel.json`.
  - **Backend + Database:** **Azure VM** (`40.81.233.28`, `Standard_B2ls_v2`, 2 vCPUs, 3.8 GiB RAM, Ubuntu 24.04) purchased via GitHub Student Developer Pack (\$100 credit), running two Docker containers on `ecm-net`: `ecm-backend` (`--memory=2500m`, bound to `127.0.0.1:8000`) and `ecm-postgres` (PostgreSQL 15), exposed safely over HTTPS via **Cloudflare Tunnel** (`api.vinyadocreader.dpdns.org`).
  - **Render / Supabase:** No `render.yaml` or Supabase SDK is in the code, though `backend/requirements-render.txt` is the lightweight dependency list used by `Dockerfile` (originally created to fit Render Free's 512 MB RAM and now used in the Azure Docker container so RAM stays ~174 MiB idle / ~812 MiB peak).
- **How a `git push` becomes live:**
  - Pushing to `origin/main` triggers **Vercel** to automatically rebuild `frontend/` (`npm --prefix frontend run build`) and serve `frontend/dist`.
  - On **Azure**, deployment is currently manual via SSH (`git pull origin main && docker build ... && docker rm -f ecm-backend && docker run ...`).
- **Environment variables & keeping secrets out of Git:**
  - `.gitignore` excludes `.env`, `.env.*`, and `backend/.env`. Only templates (`backend/.env.example`, `backend/.env.deployment.example`) are committed.
  - Active Azure `~/backend.env` variables: `DATABASE_URL`, `JWT_SECRET`, `BATCH_WORKERS`, `GOOGLE_CLIENT_ID`, `STORAGE_DIR`, `ENABLE_EXTERNAL_AI` (`false`), `FAST_EXTERNAL_VISION` (`false`), `ENCRYPTION_KEY`.
- **How Frontend talks to Backend & DB in production:**
  - Browser calls `/api/...` on Vercel → `vercel.json` rewrites `/api/(.*)` to `https://api.vinyadocreader.dpdns.org/api/$1` → Cloudflare Tunnel routes to `127.0.0.1:8000` on Azure (`ecm-backend`) → `ecm-backend` talks to `ecm-postgres` over the private Docker network `ecm-net` (Postgres is never exposed to the public internet).
- **Free-tier limits & cold-start issues:**
  - **Azure Student Pack:** \$100 credit; `Standard_B2ls_v2` costs ~\$0.0448/hr (~3 months runtime), **no cold starts** because Docker keeps it running 24/7.
  - **Render Free (if used):** 512 MB RAM limit and spins down after 15 minutes idle (~30–50s cold start), which is why `pingBackendWithColdStartRetry` exists in `frontend/src/api/client.ts`.
  - **Azure VM in code:** No Azure SDK is imported in Python/TS; Azure is purely the Linux Docker host.

---

## 6. HOW TO RUN IT LOCALLY

### Prerequisites
- Python **3.11**
- Node.js **20+** & `npm`
- **Tesseract OCR** installed on PATH (for scanned image OCR)

### Exact Commands from a Fresh Clone
1. **Backend setup:**
   ```powershell
   git clone https://github.com/vinyareddy39/ai-driven-ingestion-and-classification.git
   cd ai-driven-ingestion-and-classification\backend
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements-render.txt
   copy .env.example .env
   uvicorn app.api.app:app --reload --port 8000
   ```
2. **Frontend setup (new terminal):**
   ```powershell
   cd ai-driven-ingestion-and-classification\frontend
   npm install
   npm run dev
   ```
   Open `http://localhost:5173`. (Vite proxies `/api` or uses `VITE_API_URL=http://127.0.0.1:8000`.)
3. **Run tests:**
   ```powershell
   # Backend tests
   pytest backend\tests -v
   # Frontend build & unit tests
   npm --prefix frontend run build
   npm --prefix frontend test
   ```

### Common Errors & Fixes
- **`pytesseract.TesseractNotFoundError`:** Install Tesseract OCR and ensure `tesseract` is on `PATH` (or set `TESSERACT_CMD` in `backend/.env`).
- **`OperationalError` / DB connection refused:** Leave `DATABASE_URL=sqlite:///./data/ecm_pipeline.db` for local runs instead of a remote Postgres URL.
- **CORS error on `localhost:5173`:** Ensure `CORS_ORIGINS` includes `http://localhost:5173` (already in `app.py` default `origins` list).

---

## 7. KEY CODE WALKTHROUGH (Open These Live in an Interview)

1. **[backend/app/api/app.py](file:///C:/ml/backend/app/api/app.py)** (`create_app`, `lifespan`):
   - Shows how the FastAPI app boots, runs `init_db()`, recovers interrupted `Reading` files on startup, configures CORS + GZip + security headers, starts the hourly retention thread, and mounts `auth_router` + `documents_router`.
2. **[backend/app/core/jwt_auth.py](file:///C:/ml/backend/app/core/jwt_auth.py)** (`hash_password`, `create_token`, `decode_token`, `get_current_user`):
   - Clean, self-contained 143-line file showing bcrypt hashing, manual HS256 HMAC-SHA256 JWT signing/verification with `hmac.compare_digest` (prevents timing attacks), and reading tokens from either `Authorization: Bearer` or `access_token` cookie.
3. **[backend/app/core/privacy.py](file:///C:/ml/backend/app/core/privacy.py)** (`is_external_ai_allowed`, `external_ai_scope`):
   - Uses Python's `contextvars.ContextVar` so even when multiple users' batches run concurrently in worker threads, User A's `"Allow outside AI"` setting can never leak into User B's `"Server-only"` thread, and server-level `ENABLE_EXTERNAL_AI=false` overrides everything.
4. **[backend/app/core/preprocessing.py](file:///C:/ml/backend/app/core/preprocessing.py)** (`load_image_bgr`, `assess_page_quality`, `preprocess_image`):
   - Normalizes any visual file before OCR: fixes EXIF orientation, composites transparent PNGs onto white, detects 0°/90°/180°/270° rotation, deskews tilted scans, inverts dark-mode screenshots, removes background shadows, and mildly sharpens blurred scans.
5. **[backend/app/core/layout_extractor.py](file:///C:/ml/backend/app/core/layout_extractor.py)** (`_run_page_ocr_with_fallback`, `LayoutAwareExtractor.extract_from_file`):
   - Implements the cost-aware cascade: skips blank pages, reads digital PDFs directly via PyMuPDF, runs fast Tesseract (~155 ms) on clean scans, escalates by **OCR quality score** (never raw character count) to `RapidOCR`, detects structured tables, and converts table cells into `Header (Row N)` fields when colon labels are absent.
6. **[backend/app/models/db.py](file:///C:/ml/backend/app/models/db.py)** (`EncryptedText`, `UserModel`, `BatchModel`, `FileModel`, `FieldModel`):
   - Shows the relational schema, cascade deletes, and transparent column-level Fernet encryption (`EncryptedText`).
7. **[frontend/src/utils/localPreview.ts](file:///C:/ml/frontend/src/utils/localPreview.ts)** (`getOrCreateImagePreview`, `renderPdfPageToUrl`):
   - Eliminates preview loading lag by caching local `File` objects at upload time and rendering PDF pages directly in-browser with `pdfjs-dist` into JPEG blob URLs, racing against server previews.

---

## 8. INTERVIEW QUESTIONS WITH ANSWERS (42 Questions)

*(Each answer is written in natural, spoken language you can say out loud.)*

### A. Project & Design Decisions
1. **Why did you build this project?**
   "I noticed that small offices and teams get documents in completely unpredictable formats—digital PDFs, phone photos, dark-mode screenshots, tables, and ZIPs—and still enter them manually. I wanted to build an end-to-end system that handles any format, protects sensitive personal data by default, and still keeps a human in the loop for uncertain extractions."
2. **Why FastAPI instead of Django or Flask?**
   "FastAPI gave me automatic request validation with Pydantic, built-in OpenAPI docs, async support, and very low boilerplate, which made it easy to pair Python's OCR and OpenCV ecosystem with a modern React frontend."
3. **Why did you choose a local OCR cascade (`Tesseract` → `RapidOCR`) instead of calling Gemini or GPT-4o on every file?**
   "Two reasons: privacy and cost. Calling an external LLM on every document sends user PII outside our server and adds API cost and rate limits. By running PyMuPDF for digital files and Tesseract escalating to RapidOCR for hard scans locally on CPU, most files stay completely private and free to process."
4. **Why not use PyTorch `TrOCR` or `LayoutLM` directly on your Azure VM?**
   "My Azure Student Pack VM has 3.8 GiB of RAM and no GPU. PyTorch plus transformer weights would push memory past the limit and cause out-of-memory crashes. Using `rapidocr-onnxruntime` keeps peak memory around 812 MiB while still handling noisy scans and dark-mode screenshots."
5. **Why PostgreSQL in production and SQLite locally?**
   "SQLite lets me run tests and local development with zero database setup, while PostgreSQL handles concurrent multi-worker writes cleanly in production via the same SQLAlchemy ORM models."
6. **Why React + TypeScript instead of plain HTML/JS or Next.js?**
   "This is a stateful, authenticated workflow app—upload, live polling, side-by-side canvas review, modals—so SEO and server-side rendering from Next.js weren't needed. React 19 with TypeScript gave me strong type safety across 20+ API interfaces."
7. **Why did you build a human-in-the-loop "Check and Edit" screen if it's an AI/ML system?**
   "No OCR or classifier is 100% accurate on degraded real-world scans. Instead of silently accepting wrong values, flagging low-confidence files as `Review Needed` and showing the page side-by-side with extracted fields lets a human verify and correct them, and we save those corrections."

### B. Technical Deep Dives (Specific to Your Code)
8. **Walk me through what happens when a user uploads a file.**
   "The frontend creates a batch with `POST /api/batches`, uploads the files to `POST /api/batches/{id}/files`, and triggers `POST /api/batches/{id}/start`. On the backend, `routes_documents.py` checks ownership, validates file count and size limits, checks magic bytes to confirm the real file type, unpacks any ZIP safely, runs the virus scanner adapter, and dispatches background worker threads."
9. **How do you prevent someone from uploading a renamed `.exe` as `.pdf`?**
   "In `file_type_support.py`, we inspect the file's magic bytes—the binary signature at the start of the file—rather than trusting the filename extension, and reject executables, scripts, and macro-enabled formats."
10. **How do you read a digital PDF vs a scanned PDF?**
    "In `layout_extractor.py`, we first check PyMuPDF's embedded text layer. If a page has usable digital text, we extract the exact spans, font sizes, and coordinates directly without running OCR. Only pages without a text layer get rendered to images and sent through preprocessing and OCR."
11. **What does your image preprocessing pipeline actually do?**
    "In `preprocessing.py`, `load_image_bgr` fixes EXIF camera rotation and composites transparent PNGs onto a white background. Then `preprocess_image` checks 0/90/180/270-degree orientation, measures and corrects tilt skew, auto-inverts dark-mode screenshots, removes uneven shadows using morphological closing, and applies mild unsharp-mask sharpening if the image is blurred."
12. **Earlier you had a bug where noisy scans produced gibberish from Tesseract and didn't escalate to RapidOCR. How did you fix that?**
    "Previously, the fallback check compared raw text length, so 500 characters of Tesseract grain-noise gibberish looked 'longer' than 100 characters of clean RapidOCR text. I changed `_run_page_ocr_with_fallback` to reject low-confidence Tesseract noise (`< 0.35`) and compare `evaluate_ocr_quality` scores instead of raw length."
13. **How do you extract data from tables that don't have `Label: Value` colons?**
    "In `layout_extractor.py`, `_detect_tables_on_pages` groups aligned column spans into headers and rows. If colon-based field extraction finds 2 or fewer fields on a page that has a detected table, our fallback emits `Header (Row N): Cell` fields so the user doesn't see an empty panel in Check and Edit."
14. **How do you make PDF previews appear almost instantly in the browser?**
    "In `localPreview.ts`, as soon as the user selects files on the Upload screen, we cache the `File` object in memory and render PDF pages locally using `pdfjs-dist` onto a `<canvas>` converted to a JPEG blob URL. In Check and Edit, we race that local preview against the server preview, cutting display time to ~400 ms."
15. **How does your privacy toggle (`Server-only` vs `Allow outside AI`) stay thread-safe?**
    "In `privacy.py`, I used Python's `contextvars.ContextVar` wrapped in an `external_ai_scope` context manager. Every worker thread binds that specific user's `allow_external_ai` setting to its own context, and `is_external_ai_allowed()` also checks the global `ENABLE_EXTERNAL_AI` server flag first."
16. **How is document classification ("segregation") implemented?**
    "We use a hybrid classifier (`GeneralizedDocumentClassifier`) combining TF-IDF + Logistic Regression with keyword/taxonomy rules defined in `backend/config/taxonomy.yaml`. It outputs a primary type, confidence score, 2nd guess, and triggers `Review Needed` when confidence is below the minimum threshold (`0.45`) or the top two guesses are too close (`< 0.12`)."
17. **How does PII detection work without hallucinating values?**
    "We use regex and structural validators in `validators.py` and `sensitivity.py`—for example, Verhoeff checksums for Aadhaar, PAN format validation, IFSC codes, and Luhn checksums for credit card numbers—and enforce an anti-hallucination rule that only stores values grounded in the extracted page text."
18. **How do you handle a server crash while a batch is mid-reading?**
    "In `app.py`'s `lifespan` startup hook, we scan for any `FileModel` rows left stuck in `Reading` or `Queued` from before the crash and recover or mark them cleanly so users aren't stuck on an infinite spinner."
19. **How do you handle database schema changes without losing existing data?**
    "In `backend/app/models/db.py`, `init_db()` runs `Base.metadata.create_all()` for new tables and executes safe, additive `ALTER TABLE ... ADD COLUMN` checks for new columns on startup."
20. **How do you send Personal Information reports securely by email?**
    "In `personal_pdf.py` and `routes_documents.py`, we build the PDF in memory, encrypt it with **AES-256** using the password the sender typed, send it over TLS SMTP, and log only the delivery metadata in `send_audits`—the PDF password is never stored in the database or written to logs."

### C. Deployment & DevOps
21. **Explain your production network architecture from browser to database.**
    "The user loads the React app from Vercel. Any `/api/*` request is rewritten by `vercel.json` to `api.vinyadocreader.dpdns.org`, which goes through a Cloudflare Tunnel into port `127.0.0.1:8000` on my Azure Ubuntu VM. Inside Docker, `ecm-backend` talks to `ecm-postgres` over a private Docker bridge network `ecm-net`, so Postgres is never exposed to the public internet."
22. **Why did you use Cloudflare Tunnel instead of opening port 8000 directly on Azure?**
    "Cloudflare Tunnel gives me automatic HTTPS/TLS termination without managing Nginx Certbot renewals on the VM, and keeps ports 8000 and 5432 closed on the public firewall—only outbound tunnel connections and key-only SSH on port 22 are needed."
23. **How do you prevent the backend container from crashing the database on a 3.8 GiB RAM VM?**
    "I launch `ecm-backend` with `--memory=2500m` and `--restart unless-stopped`, and I also added 4 GiB of swap on the VM so `ecm-postgres` and `cloudflared` always keep enough memory headroom."
24. **How do you back up your production database?**
    "I configured a daily `pg_dump | gzip` cron job on the Azure VM and tested restoring from a dump, though off-server automated upload to external object storage is something I plan to automate next."

### D. Security
25. **How do you prevent User A from reading or deleting User B's documents?**
    "Every batch and file endpoint in `routes_documents.py` uses `Depends(get_current_user)` and explicitly checks `BatchModel.user_id == user.id` (over 30 ownership checks across the router), returning 403/404 if another user owns the batch."
26. **How are passwords and JWTs secured?**
    "Passwords are salted and hashed with `bcrypt` (`rounds=10`). JWTs are signed with `HS256` using `JWT_SECRET` from environment variables and verified using `hmac.compare_digest` to prevent timing attacks, plus login endpoints rate-limit repeated failed attempts."
27. **What are the biggest security weaknesses in your project right now?**
    "First, the frontend still stores the JWT in `localStorage` in addition to the `HttpOnly` cookie, which means an XSS vulnerability could read the token. Second, `VIRUS_SCANNER_BACKEND` defaults to `mock` (checking only the EICAR test string) because ClamAV needs ~1.5 GB of RAM that doesn't fit on my 3.8 GiB VM. Third, `raw_text_by_page` is stored unencrypted in Postgres even when `ENCRYPTION_KEY` encrypts `FieldModel.value`."
28. **How do you defend against prompt injection inside uploaded documents?**
    "First, on production right now `ENABLE_EXTERNAL_AI=false`, so no LLM ever reads document text. When external AI is enabled, prompts separate system instructions from document text and `personal_details.py` grounds extracted values back to the document rather than letting the LLM execute arbitrary actions."
29. **How do you protect against ZIP bombs?**
    "During batch upload in `routes_documents.py`, ZIP archives are inspected before full extraction against total file count (max 500) and uncompressed size limits (max 500 MB) so a tiny compressed file cannot expand and fill the disk."

### E. Scalability & Improvements
30. **What breaks first if 10,000 users use this app at the same time?**
    "Three things: first, background OCR currently runs in Python threads inside the single FastAPI container (`ecm-backend`), which would saturate 2 vCPUs and 2.5 GB RAM under heavy concurrent uploads. Second, storing `file_blob` and `preview_data` inside PostgreSQL bloats database size and backups. Third, polling `GET /api/batches/{id}` from thousands of browsers increases API read load."
31. **How would you re-architect this to handle 10,000 users?**
    "I would move uploaded files to S3/R2 object storage (which my `storage.py` adapter already has an interface for), replace in-process threads with a Redis/Celery or SQS worker queue so OCR workers scale horizontally across multiple machines, add PgBouncer connection pooling in front of Postgres, and switch batch polling to Server-Sent Events or WebSockets."
32. **What would you improve next in the codebase if you had one more week?**
    "First, remove `localStorage` JWT storage and rely strictly on `HttpOnly` cookies. Second, replace `PyMuPDF` (AGPL-3.0) with `pypdf` + `pdfium` for cleaner commercial licensing. Third, unify the unmounted `/api/v1/*` enterprise routes or remove dead duplicate code (`workers/pipeline.py` vs `core/generalized_pipeline.py`) and add CI/CD auto-deploy to Azure via GitHub Actions."

### F. Behavioral & Honest AI Usage
33. **What was the hardest bug you faced and how did you debug it?**
    "On noisy scanned PDFs, Tesseract was returning hundreds of characters of grain-noise gibberish, and the pipeline wasn't escalating to RapidOCR because the fallback check looked at text length instead of quality. I reproduced it on a noisy Purchase Order PDF, traced `_run_page_ocr_with_fallback`, added a `< 0.35` average confidence rejection + `evaluate_ocr_quality` comparison, wrote a regression test, and verified RapidOCR extracted the clean PO fields."
34. **Another tough bug: why were PDF previews slow in Check and Edit?**
    "Each page click waited on a round-trip to Azure to render a PNG, and React StrictMode was clearing/re-creating blob URLs. I fixed it by keeping a persistent `Map` cache in `localPreview.ts`, rendering pages locally with `pdfjs-dist` to JPEG, and racing local vs server previews—dropping display time from several seconds to ~400 ms."
35. **Did AI write this project?**
    "Yes, I built this project with AI coding assistance, and I treat it like working with a fast pair programmer: I defined the product requirements, security rules, and test cases, and when bugs happened in deployment—like database URL parsing, noisy OCR gibberish, or preview latency—I traced the logs, verified fixes with pytest and Playwright, and learned how every layer works."
36. **Which part of the project do you understand best?**
    "The end-to-end document ingestion and OCR cascade—from `routes_documents.py` receiving the upload, through `preprocessing.py` and `layout_extractor.py` deciding between digital text, Tesseract, and RapidOCR, to how `App.tsx` and `localPreview.ts` display previews and extracted fields."
37. **Why did you remove Gemini/Groq from production if they give better accuracy on handwriting?**
    "Because user privacy mattered more than extra convenience. Sending unmasked document text or images to third-party APIs meant personal details like Aadhaar, PAN, or phone numbers would leave my server. Turning `ENABLE_EXTERNAL_AI=false` guarantees zero data leaves Azure, while keeping handwriting flagged for human review."
38. **Why does `App.tsx` have over 5,000 lines?**
    "It grew organically as features like the guided tour, Check & Edit, Personal Info modal, and Past Uploads were added. While I extracted `OnboardingAndPrivacy.tsx` and `localPreview.ts`, splitting `App.tsx` further into per-screen components (`UploadView`, `ResultsView`, `ReviewView`) is one of the cleanups I'd do next."
39. **Why are there routers like `routes_v1.py` and `routes_review.py` that aren't mounted in `app.py`?**
    "Those were built for an expanded enterprise API design (like `/api/v1/documents/{id}/pii/reveal` and dedicated review queues), while the SPA talks to `routes_documents.py` and `routes_auth.py`. Keeping `app.py` minimal reduced attack surface, though unused routers should be archived or integrated cleanly."
40. **How do you test changes before deploying?**
    "I run backend unit tests with `pytest backend/tests`, compile-check modified Python files with `py_compile`, run `npm --prefix frontend run build` to catch TypeScript/Vite errors, and run Playwright end-to-end tests against the live Vercel URL using synthetic documents."
41. **What happens if a user uploads an upside-down or 90-degree rotated phone photo?**
    "`detect_orientation_angle()` in `preprocessing.py` scores 0°, 90°, 180°, and 270° using fast word-confidence scoring, rotates the image upright, records `Before: 270° -> After: 0° upright` in `How this was read`, and then runs OCR."
42. **How do you ensure your automated tests don't leak real user data?**
    "All tests use synthetic generated PDFs/images (like synthetic invoices and visitor registers) and throwaway `@example.test` accounts, and `AGENTS.md` enforces never committing `.env` or real user data."

---

## 9. WEAK SPOTS IN MY PROJECT (Mention These Proactively!)

1. **JWT in `localStorage` (`frontend/src/api/client.ts`):** Exposed to XSS if a script ever injected into the page. *Fix:* Rely solely on the `HttpOnly; Secure; SameSite=Lax` cookie and remove `localStorage.getItem('token')`.
2. **Mock Virus Scanner Default (`backend/app/adapters/virus.py`):** `MockVirusScanner` only detects the EICAR test string, not real malware, and `ClamAVScanner` silently falls back to mock if unreachable. *Fix:* Run ClamAV on a dedicated worker with >= 6 GB RAM and fail closed when configured.
3. **Plaintext `raw_text_by_page` & `stage_timings` in DB (`backend/app/models/db.py`):** `EncryptedText` encrypts `FieldModel.value`, but `FileModel.raw_text_by_page` is still plaintext JSON. *Fix:* Encrypt `raw_text_by_page` with `EncryptedText` as well.
4. **`PyMuPDF` AGPL-3.0 License (`backend/requirements-render.txt`):** AGPL-3.0 requires open-sourcing server code if distributed/hosted commercially without an Artifex commercial license. *Fix:* Swap to `pypdf` (BSD-3-Clause) + `pypdfium2` (Apache-2.0/BSD).
5. **Monolithic `frontend/src/App.tsx` (5,139 lines) & Unmounted Routers (`routes_v1.py`, `routes_review.py`):** Harder to maintain and confuses new contributors. *Fix:* Split `App.tsx` into feature modules and mount or archive unused routers.
6. **Cursive Handwriting Accuracy in Local-Only Mode:** `Tesseract` + `RapidOCR` cannot reliably read messy cursive handwriting without a larger 16 GB RAM worker running `TrOCR` or a local VLM. *Fix:* Flag handwritten pages as `Review Needed` (done) and add an optional 16 GB worker later.

---

## 10. LAST-DAY CHEAT SHEET

### Numbers & Facts to Remember
- **Upload limits:** **500 files** / **500 MB** per batch; **28 supported file extensions**.
- **Database:** **23 tables** in SQLAlchemy (`PostgreSQL 15` in prod, `SQLite` locally).
- **Azure VM:** `Standard_B2ls_v2` (**2 vCPUs, 3.8 GiB RAM, 4 GiB swap**), container capped at **`--memory=2500m`**, idle ~174 MiB, peak ~812 MiB.
- **Privacy:** `ENABLE_EXTERNAL_AI=false` on live Azure → **0 external AI calls**.
- **OCR Cascade:** Digital text (`PyMuPDF`) → `skipped_blank` → `Tesseract` (~155 ms) → `RapidOCR (PP-OCRv4 ONNX)` when confidence `< 0.72` or quality is low.
- **Confidence thresholds:** `taxonomy.yaml` minimum `0.45`, ambiguity margin `0.12`; `pipeline.yaml` field review threshold `0.85`.
- **Auth & Crypto:** `bcrypt` (`rounds=10`), `HS256` JWT (7-day expiry), Fernet column encryption, **AES-256** encrypted PDF export.

### 10 Things to Try Live Tonight
1. Run `pytest backend\tests\test_fast_ocr_and_residency.py -v` and watch all 7 OCR/preprocessing tests pass.
2. Run `npm --prefix frontend run build` to verify TypeScript + Vite builds cleanly.
3. Start backend + frontend locally, register a test `@example.test` user, and trace `POST /api/register` → `POST /api/login` in browser DevTools Network tab.
4. Upload a rotated image and a dark-mode screenshot; open **How this was read** in Check and Edit to see orientation + reader used.
5. Open `backend/app/core/jwt_auth.py` and trace `create_token` and `get_current_user` line by line.
6. Open `backend/app/core/privacy.py` and trace how `ContextVar` isolates per-user privacy.
7. Open `backend/app/core/layout_extractor.py` lines 95–190 and trace why noisy scans escalate from Tesseract to RapidOCR.
8. Open `frontend/src/utils/localPreview.ts` and trace how `pdfjs-dist` renders previews locally.
9. Test changing a field in **Check and Edit**, click **Save changes**, and inspect `PUT /api/files/{id}/fields` in Network tab.
10. Practice saying the **30-second pitch** and **2-minute explanation** out loud twice without looking at the screen!
