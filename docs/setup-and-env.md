# Setup & Environment Variables

## 1. Prerequisites

- **Python**: 3.11+
- **Node.js**: 20+ and `npm`
- **Tesseract OCR** & **Poppler** (optional for local scanned-PDF/image OCR fallback)
- **PostgreSQL 16** (production) or **SQLite** (local development default)

---

## 2. Local Development Setup

### Backend

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# Minimal production-style install (fast, relies on Tesseract + PyMuPDF + optional external AI)
pip install -r requirements-render.txt

# OR full local ML stack (PyTorch, TrOCR, GLiNER, PaddleOCR, Presidio)
# pip install -r requirements.txt

uvicorn app.api.app:app --reload --port 8000
```

### Frontend

```powershell
cd frontend
npm install
npm run dev
```

The frontend runs on `http://localhost:5173` and proxies or targets the backend URL configured via `VITE_API_URL` (defaults to `http://localhost:8000` locally).

---

## 3. Environment Variables Reference

Configured via `backend/.env` or container environment variables (`backend/app/core/settings.py`):

### Core & Security
| Variable | Default (Local) | Description |
| :--- | :--- | :--- |
| `APP_ENV` / `ENVIRONMENT` | `local` | `local` or `production` (enforces `validate_production_safety()`) |
| `DATABASE_URL` | `sqlite:///./data/ecm_pipeline.db` | SQLAlchemy DB URL (`postgresql+psycopg://...` in production) |
| `SECRET_KEY` / `JWT_SECRET` | `""` | >=32-char random secret for HS256 JWT signing (required in production) |
| `DATA_ENCRYPTION_KEY` | `None` | 32-byte/Fernet key for encrypting sensitive data at rest (required in production) |
| `CORS_ORIGINS` | `localhost,vercel.app,vinyareddy39.github.io` | Comma-separated allowed browser origins |
| `AUTH_ALLOW_ROLE_HEADER` | `false` | Must remain `false` in production |

### External AI & Processing Limits
| Variable | Default | Description |
| :--- | :--- | :--- |
| `ENABLE_EXTERNAL_AI` | `false` | Master opt-in gate; when `false`, no document content leaves the server |
| `GEMINI_API_KEY` | `None` | Google Gemini API key for fast vision/text extraction |
| `GROQ_API_KEY` | `None` | Groq API key for fast digital text extraction |
| `BATCH_WORKERS` | `4` | Worker concurrency for batch processing |
| `MAX_UPLOAD_MB` / `MAX_BATCH_MB` | `500` / `500` | Maximum single-file and total batch upload size in MB |
| `OCR_ENGINE` | `hybrid` | `hybrid`, `tesseract`, or `trocr` |
| `OCR_FALLBACK_ENABLED` | `true` | Enable quality-gated TrOCR fallback |
| `HF_GLINER_ENABLED` | `true` | Enable GLiNER PII NER (`urchade/gliner_multi_pii-v1`) |
| `HF_EMBEDDING_ENABLED` | `true` | Enable `BAAI/bge-small-en-v1.5` embeddings for clustering |
| `DELETE_UPLOAD_AFTER_PROCESSING` | `false` | Keep uploaded files on disk unless retention/delete removes them |

### Google Sign-In
| Variable | Description |
| :--- | :--- |
| `GOOGLE_CLIENT_ID` (backend) | Google OAuth 2.0 Web Client ID for ID token audience verification |
| `VITE_GOOGLE_CLIENT_ID` (frontend build) | Same Google Client ID baked into the Vite frontend bundle |

### Email Sending, Verification & Webhooks
| Variable | Default | Description |
| :--- | :--- | :--- |
| `SMTP_HOST`, `SMTP_PORT` | `None`, `587` | SMTP server with STARTTLS (`587`) |
| `SMTP_USERNAME`, `SMTP_PASSWORD` | `None` | SMTP credentials |
| `SMTP_FROM_EMAIL`, `SMTP_FROM_NAME` | `notifications@ecm.local` | Sender identity |
| `EMAIL_VERIFY_PROVIDER`, `EMAIL_VERIFY_API_KEY` | `None` | Recipient verification provider (`abstract`, `zerobounce`, `kickbox`) |
| `EMAIL_WEBHOOK_SECRET` | `None` | Shared secret to verify signed delivery/bounce webhooks |
| `SEND_LIMIT_PER_MIN`, `SEND_LIMIT_PER_HOUR` | `10`, `100` | Per-user email send rate limits |
| `SEND_LIMIT_PER_RECIPIENT_10M` | `5` | Per-recipient rate limit per 10 minutes |
| `EMAIL_CHECK_LIMIT_PER_MIN` | `20` | Uncached email verification checks per minute per user |

### Off-Server Encrypted Backups
| Variable | Description |
| :--- | :--- |
| `BACKUP_ENCRYPTION_KEY` | Fernet key kept separate from backups |
| `BACKUP_S3_ENDPOINT`, `BACKUP_S3_BUCKET`, `BACKUP_S3_ACCESS_KEY`, `BACKUP_S3_SECRET_KEY` | S3/R2/B2 destination for encrypted daily/weekly backups |
| `BACKUP_ALERT_EMAIL` | Admin email notified if backup fails or is >36h old |

---

## 4. Running Tests

```powershell
# Backend unit & integration tests
cd backend
pytest tests/ -q

# Frontend unit tests & build
cd frontend
npm test
npm run build
```
