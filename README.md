# Document Reader

![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.115%2B-009688?logo=fastapi&logoColor=white)
![React](https://img.shields.io/badge/React-19.3-61DAFB?logo=react&logoColor=black)
![TypeScript](https://img.shields.io/badge/TypeScript-5.7-3178C6?logo=typescript&logoColor=white)
![PyTorch](https://img.shields.io/badge/PyTorch-2.6%2Bcu124-EE4C2C?logo=pytorch&logoColor=white)
![PaddleOCR](https://img.shields.io/badge/PaddleOCR-3.8-2932E1)
![Hugging Face](https://img.shields.io/badge/Hugging%20Face-TrOCR%20%7C%20GLiNER%20%7C%20BGE-FFD21E)

An AI-powered **Intelligent Document Processing (IDP) and Workflow Automation System** built with **FastAPI**, **React 19**, **PyMuPDF**, **PaddleOCR**, and **Hugging Face Transformers**. Document Reader ingests multi-file batches (up to **500 MB combined**), extracts structured key-value fields and tables, detects and associates personal information across documents, automatically discovers unfamiliar document categories, and supports interactive human-in-the-loop review.

### Live Deployments
- **Vercel:** https://ai-driven-ingestion-and-classificat.vercel.app
- **GitHub Pages:** https://vinyareddy39.github.io/ai-driven-ingestion-and-classification/

---

## Table of Contents

- [1. Project Overview](#1-project-overview)
- [2. Key Features](#2-key-features)
- [3. Technology Stack](#3-technology-stack)
- [4. System Architecture](#4-system-architecture)
- [5. Project Structure](#5-project-structure)
- [6. Installation and Setup](#6-installation-and-setup)
- [7. Environment Variables](#7-environment-variables)
- [8. API Documentation](#8-api-documentation)
- [9. Processing Workflow](#9-processing-workflow)
- [10. Deployment](#10-deployment)
- [11. Screenshots](#11-screenshots)
- [12. Contributing](#12-contributing)

---

## 1. Project Overview

Document Reader provides a decoupled full-stack pipeline for reading, structuring, classifying, and reviewing heterogeneous English documents:

- **Decoupled Client & Server**: A React + TypeScript Single Page Application (`/frontend`) communicates over REST (`/api`) with a FastAPI server (`/backend`) backed by SQLAlchemy and a 4-worker concurrent background pool.
- **Format Coverage**: Supports `.pdf` (digital and scanned), `.png`, `.jpg`, `.jpeg`, `.tiff`, `.tif`, `.bmp`, `.docx`, `.txt`, `.csv`, `.xlsx`, and `.eml`.
- **Hybrid AI Extraction**: Combines native PDF parsing (**PyMuPDF**), primary English OCR (**PaddleOCR `PP-OCRv5_mobile`**), quality-gated Hugging Face OCR fallback (**TrOCR**), zero-shot PII NER (**GLiNER**), semantic clustering (**BAAI/bge-small-en-v1.5**), and a **scikit-learn** classifier.

---

## 2. Key Features

- **Authentication & Isolation**: User registration, login, logout, and session validation (`HS256` JWT + HTTP-only cookies), with strict per-user batch and document isolation.
- **Multi-File & Nested Folder Uploads**: Drag-and-drop files or entire folder hierarchies, preserving relative paths.
- **Unsupported File Detection**: Automatically skips hidden/system files and unsupported formats with clear skip notices before upload.
- **500 MB Combined Batch Limit**: Real-time frontend capacity meter and backend 4 MB chunked streaming enforcement across `POST /api/batches` and `POST /api/batches/{batch_id}/files`.
- **4-Worker Background Processing**: Concurrent `ThreadPoolExecutor(max_workers=4)` pipeline with live stage polling (`Waiting`, `Still reading`, `Extracting details`, `Verifying values`, `Done`).
- **Multi-Engine OCR with Fallback**:
  - **Digital PDFs**: Direct text-layer reading via PyMuPDF (no OCR overhead).
  - **Scanned PDFs & Images**: OpenCV preprocessing + English **PaddleOCR** (`PP-OCRv5_mobile_det` + `en_PP-OCRv5_mobile_rec`), with **Tesseract** secondary fallback and quality-gated **TrOCR** (`microsoft/trocr-base-printed` / `microsoft/trocr-base-handwritten`) fallback.
- **Grouped Extraction Results**: Results grouped by document type, displaying extracted key-value pairs, line-item tables, confidence scores, and review flags.
- **Dynamic Category Discovery & Management**: Content-based clustering using `BAAI/bge-small-en-v1.5` embeddings to discover unfamiliar document types, isolate ambiguous files into `Uncertain / Needs Review`, and **Rename**, **Merge**, or **Split** categories.
- **Personal Information Extraction & Association**:
  - **By Document** and **By Individual** views in the Personal Information modal.
  - Cross-document individual matching using reliable signals (email, phone, PAN/Aadhaar/Passport/SSN, name + DOB) while keeping conflicting namesakes separate and flagged for human review.
  - Default masking of sensitive values with per-item **Reveal / Hide** controls, plus **Add**, **Edit**, and **Delete** overrides.
- **Export Controls**: CSV export of personal information (masked or full) and complete batch **ZIP download**.
- **Instant Client-Side Document Preview**: Local browser `Blob` + **PDF.js** (`pdfjs-dist`) rendering decoupled from backend OCR queues, with zoom, pan, page switching, and OCR bounding-box highlighting.
- **Human Review & Reprocessing**: Inline field editing, label suggestions, bulk clean verification, reprocessing (`Do again`), and batch clearing.

---

## 3. Technology Stack

| Layer | Technologies & Versions |
| :--- | :--- |
| **Frontend** | React `19.3`, TypeScript `5.7`, Vite `8.3`, Tailwind CSS `3.4`, `pdfjs-dist` `6.5`, `@tanstack/react-query` `5.108`, `react-router-dom` `7.18`, `lucide-react` |
| **Backend API** | Python `3.11+`, FastAPI `>=0.115.0`, Uvicorn `>=0.30.0`, Pydantic `>=2.8.0`, `pydantic-settings`, `python-dotenv`, `python-multipart` |
| **Database & Migrations** | SQLAlchemy `>=2.0.0`, Alembic `>=1.13.0`, SQLite (local default), PostgreSQL (`psycopg2-binary`, production) |
| **Storage** | Local filesystem (`./data/storage`) or S3-compatible object storage (`boto3`, `minio`) |
| **Document Parsing & CV** | PyMuPDF (`fitz >=1.24.0`), OpenCV (`opencv-python-headless >=4.10.0`), Pillow (`>=10.4.0`), `python-docx`, `pypdf` |
| **OCR Engines** | PaddleOCR (`>=3.0.0`, `PP-OCRv5_mobile_det` + `en_PP-OCRv5_mobile_rec`), Tesseract (`pytesseract >=0.3.10`), Hugging Face TrOCR (`microsoft/trocr-base-printed`, `microsoft/trocr-base-handwritten`) |
| **AI / NLP & ML** | PyTorch (`>=2.2.0`, CUDA + CPU), Transformers (`>=4.44.0`), GLiNER (`>=0.2.16`, `urchade/gliner_multi_pii-v1`), BGE Embeddings (`BAAI/bge-small-en-v1.5`), scikit-learn (`>=1.5.0`), Presidio |
| **Security** | `HS256` JWT + HTTP-only cookies, `bcrypt` & `argon2-cffi`, Fernet (`cryptography`) column-level `EncryptedText` |
| **Testing & Tooling** | Pytest, Vitest `4.1`, Testing Library, Playwright `1.65`, Locust `2.31`, `oxlint`, Cloudflare Tunnel (`cloudflared`) |

---

## 4. System Architecture

```mermaid
flowchart TB
    User["Browser User"] --> UI["React 19 + TypeScript SPA<br/>(PDF.js + Local Blob Preview)"]
    UI -->|"/api/* REST + JWT Cookie"| API["FastAPI Backend<br/>(routes_auth, routes_documents)"]

    API --> DB[("SQLite / PostgreSQL<br/>+ Fernet EncryptedText")]
    API --> Store[("Local Disk / S3 Storage<br/>4 MB Streaming Chunks")]
    API --> Pool["4-Worker ThreadPoolExecutor<br/>(process_batch_background)"]

    Pool --> Parse["LayoutAwareExtractor<br/>(PyMuPDF / DOCX / OpenCV Preprocess)"]
    Parse -->|"Digital PDFs"| Digital["Native Text Layer"]
    Parse -->|"Scanned PDFs & Images"| Paddle["PaddleOCR English<br/>(PP-OCRv5_mobile + SHA-256 Cache)"]
    Paddle -->|"Low Quality / Confidence"| Router["IntelligentOCRRouter"]
    Router -->|"Fallback"| TrOCR["Hugging Face TrOCR<br/>(Printed / Handwritten)"]
    Router -->|"Backup"| Tess["Tesseract OCR"]

    Digital & Paddle & TrOCR & Tess --> Extract["Key-Value & Table Extraction<br/>(personal_details.py + HybridPIIExtractor)"]
    Extract --> GLiNER["GLiNER NER + Validators<br/>(Verhoeff / Luhn / IBAN / Regex)"]
    GLiNER --> Assoc["Cross-Doc Person Association<br/>(Conflict-Aware Matching)"]

    Extract --> Clf["GeneralizedDocumentClassifier<br/>(TF-IDF + LogReg + Taxonomy)"]
    Extract --> Cluster["Dynamic Category Discovery<br/>(BAAI/bge-small-en-v1.5 Embeddings)"]

    Assoc & Clf & Cluster --> DB
```

### Architectural Highlights
- **Single-Load Model Reuse**: `PaddleOCRProvider`, `TrOCRProvider`, `GLiNERProvider`, and `BGEEmbeddingProvider` load once as thread-safe singletons and cache inference outputs by SHA-256 hash.
- **Database & Encryption**: 16 SQLAlchemy tables (`users`, `batches`, `files`, `fields`, `corrections`, `personal_overrides`, `personal_correction_logs`, `ecm_documents`, `stage_executions`, `audit_events`, `review_tasks`, `config_history`, `pipeline_jobs`, `downloads`, `multipart_uploads`, `notifications`) protect sensitive values at rest using Fernet (`EncryptedText`).

---

## 5. Project Structure

```text
ml/
├── backend/
│   ├── app/
│   │   ├── adapters/                 # Sklearn classifier & TrOCR/Hybrid OCR adapters
│   │   ├── api/                      # FastAPI app, auth, documents, ingest, observability routes
│   │   ├── core/
│   │   │   ├── clustering/           # BGE embeddings & dynamic category discovery
│   │   │   ├── extraction/           # GLiNER NER, validators, evidence mapping, person association
│   │   │   ├── ocr/                  # PaddleOCR, TrOCR, quality gate, comparator, OCR router
│   │   │   ├── document_classifier.py
│   │   │   ├── generalized_pipeline.py
│   │   │   ├── layout_extractor.py
│   │   │   ├── personal_details.py
│   │   │   └── settings.py
│   │   ├── models/                   # SQLAlchemy models & Fernet encryption (db.py)
│   │   └── workers/                  # Background pipeline workers & retry/DLQ helpers
│   ├── config/                       # YAML taxonomy, routing, and detector rules
│   ├── migrations/                   # Alembic database migrations
│   ├── tests/                        # Pytest unit, validation, and integration suites
│   ├── .env.example                  # Backend environment variable template (no secrets)
│   ├── alembic.ini                   # Alembic configuration
│   ├── Dockerfile                    # Backend container definition
│   ├── pytest.ini                    # Pytest config
│   └── requirements.txt              # Python dependencies
├── frontend/
│   ├── src/
│   │   ├── api/                      # Typed API client & interfaces (client.ts)
│   │   ├── utils/                    # Client-side local Blob & PDF.js preview cache
│   │   ├── App.tsx                   # 5-screen application UI
│   │   └── main.tsx                  # React entry point
│   ├── .env.example                  # Frontend environment template (no secrets)
│   ├── package.json                  # Frontend dependencies & scripts
│   └── vite.config.ts                # Vite dev server & /api proxy config
├── evidence/                         # Benchmark logs, evaluation CSVs, and screenshots
├── .gitignore                        # Excludes .env, venvs, node_modules, logs, runtime data
└── README.md                         # Project documentation
```

---

## 6. Installation and Setup

### Prerequisites
- **Python 3.11+**
- **Node.js 18+** & **npm**
- *(Optional)* NVIDIA CUDA GPU (recommended >= 6 GB VRAM for faster TrOCR/GLiNER/BGE inference; CPU fallback is automatic)
- *(Optional)* Local Tesseract binary if you want Tesseract as an additional secondary backup

### 1. Clone the Repository
```bash
git clone <your-repository-url>
cd ml
```

### 2. Backend Setup (Virtual Environment, Dependencies & Env)
```bash
cd backend
python -m venv .venv311

# Windows (PowerShell)
.\.venv311\Scripts\Activate.ps1
# Linux / macOS
# source .venv311/bin/activate

pip install -r requirements.txt
```
Create `backend/.env` from `backend/.env.example`:
```bash
cp .env.example .env
```
Set a strong `JWT_SECRET` and `DATA_ENCRYPTION_KEY` in `backend/.env`.

### 3. Database Setup & Migrations
SQLite (`sqlite:///./data/ecm_pipeline.db`) initializes automatically on startup via `init_db()`. To run Alembic migrations explicitly (especially for PostgreSQL):
```bash
cd backend
alembic upgrade head
```

### 4. OCR & Hugging Face Model Cache
Pretrained models (`PP-OCRv5_mobile_det`, `en_PP-OCRv5_mobile_rec`, `urchade/gliner_multi_pii-v1`, `BAAI/bge-small-en-v1.5`, and optional `microsoft/trocr-base-printed` / `handwritten`) are lazy-loaded on first use and cached locally (`HF_MODEL_CACHE=./data/hf_cache` and `~/.paddlex/official_models`).

### 5. Frontend Setup
```bash
cd frontend
npm install
cp .env.example .env
```

### 6. Start the Application
**Terminal 1 — Backend API (runs with the 4-worker `ThreadPoolExecutor` background pool built into `process_batch_background`):**
```bash
cd backend
uvicorn app.api.app:app --host 127.0.0.1 --port 8000
```
Interactive Swagger API docs are available at `http://127.0.0.1:8000/docs`.

**Terminal 2 — Frontend Dev Server:**
```bash
cd frontend
npm run dev -- --host 0.0.0.0 --port 5173
```
Open `http://localhost:5173` in your browser.

### 7. Running Tests
```bash
# Backend validation & unit tests
cd backend
pytest tests/test_real_world_validation.py tests/test_idp_upgrade.py tests/test_personal_details.py -v

# Frontend tests & production build
cd frontend
npm test
npm run build
```

---

## 7. Environment Variables

Configure `backend/.env` using [`backend/.env.example`](file:///C:/ml/backend/.env.example) (never commit `.env` or real secrets):

```dotenv
# Core & Server
APP_ENV=local
ENVIRONMENT=local
PORT=8000
LOG_LEVEL=INFO
CORS_ORIGINS=http://localhost:5173,http://127.0.0.1:5173

# Upload & Concurrency Limits
MAX_UPLOAD_MB=500
MAX_BATCH_MB=500
BATCH_WORKERS=4

# Database & Storage
DATABASE_URL=sqlite:///./data/ecm_pipeline.db
STORAGE_BACKEND=local
STORAGE_LOCAL_DIR=./data/storage
DELETE_UPLOAD_AFTER_PROCESSING=true
DOWNLOAD_EXPIRY_HOURS=24
ALLOW_LOCAL_EXPORT=true

# Security & Encryption (generate random secrets before production)
JWT_SECRET=
SECRET_KEY=
JWT_ALGORITHM=HS256
ACCESS_TOKEN_MINUTES=30
REFRESH_TOKEN_DAYS=7
DATA_ENCRYPTION_KEY=
ENCRYPTION_KEY=
AUTH_ALLOW_ROLE_HEADER=false
ENABLE_EXTERNAL_AI=false

# OCR & Hugging Face Models
OCR_ENGINE=hybrid
OCR_BATCH_SIZE=8
OCR_USE_GPU=false
OCR_DPI=200
OCR_CACHE_ENABLED=true
OCR_PADDLE_ENABLED=true
OCR_FALLBACK_ENABLED=true
OCR_COMPARE_RESULTS=true
OCR_CONFIDENCE_THRESHOLD=0.78

HF_OCR_ENABLED=true
HF_MODEL_CACHE=./data/hf_cache
HF_DEVICE=auto
HF_TOKEN=
HF_TROCR_ENABLED=true
HF_TROCR_MODEL=microsoft/trocr-base-printed
HF_TROCR_HANDWRITTEN_MODEL=microsoft/trocr-base-handwritten
HF_GLINER_ENABLED=true
HF_GLINER_MODEL=urchade/gliner_multi_pii-v1
HF_EMBEDDING_ENABLED=true
HF_EMBEDDING_MODEL=BAAI/bge-small-en-v1.5
```

And in `frontend/.env`:
```dotenv
VITE_API_URL=http://localhost:8000
```
*(In local Vite dev mode, `/api` requests also proxy automatically to `http://127.0.0.1:8000` via `vite.config.ts`.)*

---

## 8. API Documentation

All `/api/batches*` and `/api/files*` endpoints require authentication (`Authorization: Bearer <token>` or HTTP-only `access_token` cookie).

### Authentication
| Method | Endpoint | Purpose |
| :--- | :--- | :--- |
| `POST` | `/api/register` | Create a new user account (`name`, `email`, `password`) |
| `POST` | `/api/login` | Authenticate user and return JWT `token` + cookie |
| `POST` | `/api/logout` | Clear auth session cookie |
| `GET` | `/api/me` | Return current signed-in user profile |

### Batch Upload, Status & Export
| Method | Endpoint | Purpose |
| :--- | :--- | :--- |
| `POST` | `/api/batches` | Upload initial files (`multipart/form-data`, 500 MB batch limit) and start 4-worker processing |
| `POST` | `/api/batches/{batch_id}/files` | Append files to an existing batch (enforces combined 500 MB limit) |
| `POST` | `/api/batches/{batch_id}/start` | Trigger background processing for a batch |
| `GET` | `/api/batches` | List user batches |
| `GET` | `/api/batches/{batch_id}` | Fetch batch status, progress, files, extracted fields, tables, and timings |
| `GET` | `/api/batches/{batch_id}/download` | Export processed batch documents and JSON/CSV outputs as a ZIP archive |
| `DELETE` | `/api/batches/{batch_id}` | Delete a batch and its stored artifacts |

### Dynamic Categories & Personal Information
| Method | Endpoint | Purpose |
| :--- | :--- | :--- |
| `GET` | `/api/batches/{batch_id}/categories` | Cluster documents via `BAAI/bge-small-en-v1.5` and return discovered categories |
| `POST` | `/api/batches/{batch_id}/categories/rename` | Rename a category (`category_id`, `new_name`, optional `new_description`) |
| `POST` | `/api/batches/{batch_id}/categories/merge` | Merge `source_category_id` into `target_category_id` |
| `POST` | `/api/batches/{batch_id}/categories/split` | Split selected `file_ids` into a new category |
| `GET` | `/api/batches/{batch_id}/personal-details` | Return personal details grouped both by file (`files`) and by individual (`person_profiles`) |
| `POST` | `/api/files/{file_id}/personal-details/mark` | Mark/unmark a field as personal |
| `POST` | `/api/files/{file_id}/personal-details/add` | Manually add a personal detail override |
| `PUT` | `/api/files/{file_id}/personal-details/{override_id}` | Edit a personal detail override |
| `DELETE` | `/api/files/{file_id}/personal-details/{override_id}` | Remove a personal detail override |

### File Inspection, Review & Health
| Method | Endpoint | Purpose |
| :--- | :--- | :--- |
| `GET` | `/api/files/{file_id}` | Fetch single file metadata, extracted fields, tables, and bounding boxes |
| `PUT` | `/api/files/{file_id}/fields` | Persist human review edits and corrections |
| `PATCH` | `/api/files/{file_id}/type` | Override document type classification |
| `POST` | `/api/files/{file_id}/reprocess` | Re-run the extraction pipeline on a file |
| `POST` | `/api/files/{file_id}/retry` | Retry a failed file |
| `GET` | `/api/health/workers` | Check worker pool, OCR readiness, and database health |

---

## 9. Processing Workflow

```mermaid
flowchart LR
    A["File Upload<br/>(<= 500 MB Batch)"] --> B["Validation &<br/>4 MB Streaming"]
    B --> C["Batch Creation<br/>(SHA-256 Dedup)"]
    C --> D["4-Worker Background<br/>Processing"]
    D --> E["Document Parsing<br/>(PyMuPDF / DOCX / OpenCV)"]
    E --> F["Primary & Fallback OCR<br/>(PaddleOCR -> TrOCR / Tesseract)"]
    F --> G["Key-Value, Table &<br/>GLiNER PII Extraction"]
    G --> H["Classification &<br/>Individual Association"]
    H --> I["BGE Dynamic<br/>Category Clustering"]
    I --> J["Encrypted DB &<br/>Evidence Storage"]
    J --> K["Human Review<br/>(Check & Edit / Categories)"]
    K --> L["CSV / ZIP Export"]
```

---

## 10. Deployment

### Local Development vs. Production
| Aspect | Local Development | Production Deployment |
| :--- | :--- | :--- |
| **Database** | SQLite (`sqlite:///./data/ecm_pipeline.db`) | Managed PostgreSQL (`DATABASE_URL=postgresql://...`) |
| **File Storage** | Local disk (`./data/storage`) | Persistent S3-compatible storage (`STORAGE_BACKEND=s3`, e.g., AWS S3, MinIO, Cloudflare R2) |
| **Frontend** | Vite dev server (`localhost:5173`) | Static build (`npm run build` → `frontend/dist`) on Vercel / CDN |
| **Backend & Workers** | Single `uvicorn` process (`ThreadPoolExecutor(max_workers=4)`) | Dedicated FastAPI web service + persistent worker containers with `APP_ENV=production` |
| **Security** | Local `.env` | Strict `validate_production_safety()` enforces 32+ char `JWT_SECRET`, `DATA_ENCRYPTION_KEY`, non-wildcard `CORS_ORIGINS`, and `AUTH_ALLOW_ROLE_HEADER=false` |

> [!IMPORTANT]
> In containerized/ephemeral cloud environments, configure `STORAGE_BACKEND=s3` so uploaded documents, ZIP exports, and reprocessing survive container restarts, and run background workers with sufficient RAM/VRAM for PaddleOCR, GLiNER, and BGE models.

---

## 11. Screenshots

| Screen | Preview |
| :--- | :--- |
| **Upload & 500 MB Batch Meter** | *[Placeholder: Upload screen with nested folder drag-and-drop and combined 500 MB capacity bar]* |
| **Results & Discovered Categories** | *[Placeholder: Results tables with Discovered Categories panel (Rename / Merge / Split)]* |
| **Personal Information (By Document & By Individual)** | *[Placeholder: Personal Information modal showing grouped individuals, masking, and reveal controls]* |
| **Check and Edit (Local Preview + BBox Highlighting)** | ![Check and Edit Screen](evidence/20261126-235800/after_detail_view_invoice.png) |

---

## 12. Contributing

1. Fork or branch from the main repository (`git checkout -b feature/<your-feature>`).
2. Keep backend changes covered by `pytest` (`backend/tests/`) and frontend changes verified with `npm run build` and `npm test`.
3. Never commit `.env` files, API keys, model cache directories, or sample personal data.
4. Open a pull request with a clear summary of changes, test commands run, and observed results.
