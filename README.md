# AI-Driven Document Ingestion, Classification & Routing System

An enterprise-grade Intelligent Document Processing (IDP) and Enterprise Content Management (ECM) platform that ingests heterogeneous documents (digital PDFs, scanned images, Office files, spreadsheets, emails, and archives), extracts structured key-value fields and tables, detects Personally Identifiable Information (PII), classifies and clusters documents without hardcoded rules, supports human-in-the-loop review, and exports or emails AES-256 encrypted PII reports.

---

## Problem Statement

Organizations receive high volumes of unstructured and semi-structured documents across inconsistent formats, orientations, and scan qualities. Manual triage, data entry, PII redaction, and routing are slow, error-prone, and difficult to audit. This system automates multi-format ingestion, extraction, classification, PII governance, and compliance-ready routing while preserving human oversight and cryptographic privacy controls.

---

## Key Features

- **28 Supported File Types + Magic-Byte Validation**: Ingests `.pdf`, `.jpg`, `.jpeg`, `.png`, `.tif`, `.tiff`, `.heic`, `.webp`, `.bmp`, `.docx`, `.doc`, `.rtf`, `.odt`, `.xlsx`, `.xls`, `.csv`, `.tsv`, `.ods`, `.txt`, `.md`, `.eml`, `.msg`, `.pptx`, `.ppt`, `.html`, `.xml`, `.json`, and `.zip` (up to 500 files / 500 MB per batch). Rejects renamed executables, scripts, macro-enabled files, encrypted files, and empty/corrupt inputs via magic-byte inspection (`backend/app/core/file_type_support.py`).
- **Dual Processing Modes**:
  - **Async Fast Path** (`async_provider_pool.py`): High-throughput PyMuPDF/text parsing and concurrent external vision/text extraction (`GEMINI_API_KEY`, `GROQ_API_KEY` when `ENABLE_EXTERNAL_AI=true`) with automatic rate-limit backoff and local fallback.
  - **Generalized Config-Driven Pipeline** (`generalized_pipeline.py`): Local layout extraction, OCR quality routing (`ocr_router.py`), arithmetic sanity checks, hybrid PII detection, multi-page logical segmentation, TF-IDF + LogisticRegression + taxonomy classification, and SLA-based routing.
- **PII Detection & Governance**: Hybrid GLiNER NER + regex pattern detection (`pii_extractor.py`), per-document and per-individual aggregation, field masking, manual add/edit/exclude overrides, and audit logging.
- **Encrypted PII PDF Delivery**: Generates an in-memory **AES-256** password-protected PDF of current batch PII and delivers it via verified-TLS SMTP with recipient email deliverability checks (MX + provider API + 24h cache), optional 6-digit confirmation code, and signed delivery/bounce webhooks.
- **Authentication & Isolation**: Email/password sign-in (Argon2/bcrypt + HS256 JWT + brute-force lockout) and **Continue with Google** (`google_sub`-keyed isolated accounts), strict per-user batch isolation, and role-based access control.
- **Persistence, Retention & Off-Server Backups**: PostgreSQL/SQLite persistence, configurable retention with 14/7/1-day expiry warnings, non-PII `batch_history` retention after deletion/expiry, and Fernet-encrypted S3/R2/B2 backups.

---

## Requirement Coverage Table

| Requirement | Status | Implementation |
| :--- | :--- | :--- |
| Multi-format OCR & Digital Extraction | Implemented | PyMuPDF, Tesseract, optional PaddleOCR/TrOCR fallback (`ocr_router.py`), async vision pool |
| Auto-Tagging & Classification | Implemented | `GeneralizedDocumentClassifier` (TF-IDF + LogisticRegression + `taxonomy.yaml`), semantic clustering (`category_discovery.py`) |
| PII Detection & Masking | Implemented | `HybridPIIExtractor` (GLiNER + regex) & `ConfigDrivenSensitiveDetector`, masking helpers |
| Config-Driven Routing | Implemented | `routing.yaml` destination + restricted vault mapping by type & `is_restricted` |
| Human-in-the-Loop Review & Overrides | Implemented | Side-by-side viewer, field/table editing, `personal_overrides`, `accept-all`, `bulk-verify-clean` |
| Confidence Thresholds & Sanity Checks | Implemented | `pipeline.yaml` (`field_review_threshold: 0.85`), `taxonomy.yaml` (`minimum_confidence: 0.45`, `ambiguity_margin: 0.12`), `sanity_checker.py` |
| Reprocessing & Retries | Implemented | Mounted `/api/files/{id}/reprocess`, `/retry`, `/retry-pages`, `/batches/{id}/retry-rate-limited` (note: bulk `/reprocess` router is unmounted) |
| Model Version Tracking | Implemented | `pipeline_version` & `registry_version` in pipeline output; `classifier_version` & `ConfigHistoryModel` in DB (`routes_v1.py` unmounted) |
| Malware / Virus Scanning | Partial | `VIRUS_SCANNER_BACKEND` defaults to `mock` in `settings.py` |
| Automated Learning from Corrections | Partial | Corrections stored in DB (`CorrectionModel`) and loaded into `LearnedRegistry`; no automated ML model retraining loop |

---

## Architecture Diagram

```mermaid
flowchart LR
    UI["React + TypeScript SPA (GitHub Pages / Vercel)"] -->|HTTPS + JWT + GZip| Proxy["Nginx (HTTPS / Let's Encrypt)"]
    Proxy --> API["FastAPI Backend (routes_auth.py, routes_documents.py)"]
    API --> Fast["Async Fast Path (Gemini / Groq / Local Fallback)"]
    API --> Pipe["Generalized Pipeline (Layout, OCR, PII, Classify, Route)"]
    API --> DB["PostgreSQL / SQLite (23 Tables)"]
    API --> Store["Persistent File Storage + Category Store"]
    API --> Mail["SMTP + Email Verify + Webhooks"]
    API --> Backup["Fernet-Encrypted S3/R2/B2 Backups"]
```

---

## Processing Workflow

```mermaid
flowchart TD
    A["1. Upload (<=500 files / 500 MB) + Magic-Byte Validation"] --> B["2. Store Raw File & Create FileModel (Waiting)"]
    B --> C{"3. Execution Path"}
    C -->|"ENABLE_EXTERNAL_AI=true"| D["Async Vision / Digital Pool (Gemini / Groq + Backoff)"]
    C -->|"Local Only / Fallback"| E["PyMuPDF / Tesseract / GeneralizedDocumentPipeline"]
    D --> F["4. Sanity Checks + Hybrid PII Detection"]
    E --> F
    F --> G["5. Classification, Semantic Clustering & Routing"]
    G --> H{"6. Confidence >= Threshold?"}
    H -->|Yes| I["Auto-Accepted (Ready)"]
    H -->|No| J["Flagged for Human Review (Check & Edit)"]
    I --> K["7. Export ZIP/CSV or Send AES-256 Encrypted PII PDF"]
    J --> K
```

---

## Technology Stack

| Layer | Technologies |
| :--- | :--- |
| **Frontend** | React 19, TypeScript 5.7, Vite 8, Tailwind CSS, Lucide Icons, `pdfjs-dist`, Vitest, Playwright |
| **Backend** | Python 3.11+, FastAPI, Uvicorn, Pydantic v2 (`pydantic-settings`), SQLAlchemy 2.0, ReportLab / PyMuPDF (`fitz`) |
| **ML & Extraction** | Scikit-Learn (TF-IDF + LogisticRegression), PyMuPDF, Tesseract, OpenCV; optional PyTorch, Transformers (TrOCR), GLiNER, BGE embeddings, PaddleOCR, Presidio |
| **Data & Persistence** | PostgreSQL 16 (production), SQLite (local dev), S3 / Cloudflare R2 / Backblaze B2 (`boto3`) |
| **Security & Auth** | Argon2 (`argon2-cffi`), bcrypt, HS256 JWT, `google-auth`, Cryptography (Fernet), AES-256 PDF encryption, TLS SMTP |
| **Infrastructure** | Docker, Nginx, Let's Encrypt (Certbot), Oracle Cloud Always Free VM, GitHub Pages, Vercel |

---

## Setup Instructions

1. **Backend**:
   ```powershell
   cd backend
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements-render.txt   # or requirements.txt for full local ML
   uvicorn app.api.app:app --reload --port 8000
   ```
2. **Frontend**:
   ```powershell
   cd frontend
   npm install
   npm run dev
   ```
3. Configure `backend/.env` before production deployment (see [docs/setup-and-env.md](docs/setup-and-env.md)).

---

## Limitations

- **Production VM Resource Constraints**: The live Oracle Cloud Always Free VM has ~1 GB total RAM (~498 MB backend container), so heavy local transformer models (TrOCR, GLiNER, BGE, PaddleOCR) are omitted from `requirements-render.txt` in production and rely on `ENABLE_EXTERNAL_AI=true` + Tesseract/PyMuPDF.
- **Unmounted Legacy/v1 Routers**: `routes_v1.py`, `routes_ingest.py`, `routes_review.py`, `routes_reprocess.py`, and `routes_observability.py` exist in `backend/app/api/` but are not mounted in `backend/app/api/app.py`.
- **Virus Scanner**: `VIRUS_SCANNER_BACKEND` defaults to `mock` in `settings.py` unless integrated with an external scanner.
- **No Automated Retraining**: Human corrections update `LearnedRegistry` label suggestions and database logs, but do not automatically retrain the Scikit-Learn classifier weights on a schedule.

---

## Detailed Documentation

- [System Architecture & Database Schema (23 Tables)](docs/architecture.md)
- [API Reference](docs/api.md)
- [Setup, Testing & Environment Variables](docs/setup-and-env.md)
- [Deployment, Backups, Retention & OAuth Guide](docs/deployment.md)
