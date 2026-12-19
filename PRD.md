# PRD.md

## 1. Current Capabilities
- **Users & Roles:** `uploader` (upload, view own batches, edit, export, send), `reviewer` (review queue), `admin` (retention policy, system health, backups).
- **Screens:**
  1. `1 Sign in`: Email/password registration & login, Google Sign-In.
  2. `2 Upload`: Drag-and-drop files/folders/ZIPs (up to 500 files / 500 MB), pre-upload staging preview, Past Uploads summary, Export Account Data card, one-time Privacy Choice & 6-step Guided Tour.
  3. `3 Reading`: Live per-file progress; finished files can be opened while others are still processing.
  4. `4 Results`: Folder filter, View Personal Information modal, Download ZIP, More menu, Category discovery.
  5. `5 Check and edit`: Side-by-side page image + `"How this was read"` diagnostics + editable Fields / Page text / Tables, corrections export.
  6. `Past uploads`: Reopen, Delete, Delete All, Send password-protected PDF.

## 2. Gaps Against Problem Statement

| Requirement | Current State | Gap / Known Issue |
| :--- | :--- | :--- |
| **Bulk scanned / mixed-format content** | Supports PDF, images (PNG/JPG/TIFF/HEIC/WEBP/BMP), DOCX, XLSX, CSV, TXT, EML, ZIP up to 500 files/batch. | Real-world cursive handwriting and low-res photos have low accuracy in local-only mode on 3.8 GiB RAM. |
| **OCR & Reader Cascade** | `page_cascade.py` routes digital PDFs → PyMuPDF, blanks → skip, clean scans → Tesseract, low-conf/tables/forms → RapidOCR. | No local VLM (`Granite-Docling-258M` / `TrOCR`) fits inside 3.8 GiB RAM without a larger/GPU worker. |
| **Auto-tagging & Classification** | Classifies document types via layout/text heuristics (+ optional external AI when enabled). | Confidence calibration is heuristic; low-resolution images without external AI often fall back to generic types or `Could not read`. |
| **Personal Information Detection** | Pattern + label extractors with masking (`masked_value`) and Reveal toggle. | **KNOWN ISSUE:** `extract_personal_details_for_file([], pages)` returns 0 items if called standalone without upstream fields in local-only mode; plain regex misses unstructured names/addresses. |
| **Routing & Human Review** | Low-confidence, blank, handwriting, and failed pages route to `Done, check` / `Failed` (`needs_review=True`). | Review queue `/v1/review` exists in backend, while SPA uses `Done, check` badges and Check & Edit. |
| **Confidence Thresholds** | Configurable (`OCR_CONFIDENCE_THRESHOLD`, `review_threshold`), sanity checks mark low-confidence fields for review. | Frontend defaults missing `type_confidence` to `0.95` (`95% match` badge) — **KNOWN ISSUE:** misleading when `type_confidence` is null. |
| **Reprocessing & Model Version Tracking** | `/files/{id}/reprocess` and `/batches/{id}/retry-rate-limited` exist; `pipeline_version`, `registry_version`, `provider_name`, `model_name` stored on `files`. | Reprocessing fails if the original file is missing from ephemeral container storage (when `STORAGE_DIR` is not mounted to `/data`). |
