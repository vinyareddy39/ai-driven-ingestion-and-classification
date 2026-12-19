# AGENTS.md

## 1. Safety Rules (Mandatory)
- **Inspect first:** Read existing code and follow existing patterns before editing. No unrelated changes, no rewrites, no new packages without approval.
- **Report before changing:** List exact changes and risks; change one thing at a time with a test.
- **No secrets anywhere:** Never print, log, commit, or paste keys, passwords, tokens, or `.env` contents. Write `[redacted]`.
- **Synthetic data only:** Use only synthetic documents and throwaway `@example.test` accounts. Never use real personal data or email unowned addresses.
- **Server safety:** Never modify, resize, or terminate the live server or database without explicit owner approval. Back up data before any schema/settings change.
- **Never weaken security:** No disabled TLS checks, no wildcard/bypass auth rules, no removed validation.
- **Honesty:** Never claim something works unless you ran it and observed output. Anything not run is `NOT TESTED`.
- **No hard-coding:** Refer to documents by number; never hard-code document labels, names, or filenames in pipeline logic.

## 2. Code Style & Patterns
- Backend: Python 3.11, FastAPI, SQLAlchemy (`backend/app/`). Keep helpers single-purpose and shared (avoid duplicating logic across routes/extractors).
- Frontend: React 19 + TypeScript (`frontend/src/`). Use explicit high-contrast colors (`#f8fafc` / `#cbd5e1` on `#0f172a` dark panels).

## 3. Running & Testing
- **Backend unit tests:** `C:\ml\.venv311\Scripts\python.exe -m pytest C:\ml\backend\tests -v`
- **Frontend build check:** `npm --prefix C:\ml\frontend run build`
- **Syntax check:** `python -m py_compile <modified_files>`

## 4. Deployment
- **Frontend:** Auto-deploys to Vercel on `git push origin main` (`vercel.json` rewrites `/api/*` to Azure).
- **Backend:** Runs on Azure VM (`40.81.233.28`) in Docker (`ecm-backend`) behind Cloudflare Tunnel (`api.vinyadocreader.dpdns.org`), using `backend/requirements-render.txt` (`Dockerfile`).

## 5. Never Touch Without Approval
- `backend/.env` or Azure `~/backend.env` secrets.
- Live database rows for real users.
- Git history rewriting (`push --force`).
