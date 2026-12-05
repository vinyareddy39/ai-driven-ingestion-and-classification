# File Segregation Investigation Report (`SEGREGATION_REPORT.md`)

**Scope:** Read-only code inspection and live API/batch verification against `http://127.0.0.1:8000` (no application code was modified during this investigation).

---

## Summary Verdicts

| Segregation Dimension | Verdict | Summary |
| :--- | :---: | :--- |
| **1. By document type** | **Yes** | Files are classified, grouped under type headings (`<div className="grp">`) in the Results UI, and sorted into `sorted_by_type/<type>/` folders + per-type Excel sheets in the ZIP download. |
| **2. By cluster (BGE embeddings)** | **Partial** | Backend `BAAI/bge-small-en-v1.5` clustering creates named groups via API (`/api/batches/{id}/categories`) with rename/merge/split, **but** the UI panel (`showCategoriesPanel`) has no trigger button left (`setShowCategoriesPanel` is never called), and there is no direct single-action "move file" between existing clusters. |
| **3. By personal information** | **Yes** | The **Personal Information** modal (`View Personal Information`) segregates files with vs. without PII (`By Document`) and groups documents & attributes by person (`By Individual`) via `associate_entities_across_batch`. |

---

## 1. Segregation by Document Type — **Yes**

### Code Evidence
- **Backend classification & ZIP folder sorting:**
  - `FileModel.doc_type` is assigned during processing by `GeneralizedDocumentClassifier`.
  - In `backend/app/api/routes_documents.py` → `download_batch_zip` (lines 3135–3166), exported files are physically written into type-based subdirectories inside the ZIP (`arcname=f"sorted_by_type/{clean_type_folder}/{f.original_name}"`), and `results.xlsx` creates a separate worksheet per document type.
- **Frontend Results grouping:**
  - In `frontend/src/App.tsx` (lines 2789–2820), `batch.files.forEach` builds `groups: Record<string, number[]>` keyed by `isFailed ? 'Could not read' : (f.type || 'Document')`.
  - Each group renders as a separate `<div className="grp">` section with an `<h2>{g}<span>{filteredIdxs.length}</span></h2>` heading and its member file cards underneath.
  - Note: The Results view provides a folder-path filter (`folderFilter`, line 1885), not a document-type filter dropdown or type tabs; type segregation is shown directly as stacked grouped sections.

### Live Verification (`batch_id: 0ee7df3d-03af-4fbc-b3ca-c4041631ce28`)
- Uploaded 5 mixed `.txt` files:
  - `inv_1.txt` → `Invoice` (`Done`)
  - `inv_2.txt` → `Invoice` (`Done`)
  - `nda_1.txt` → `Contract / Agreement` (`Done`)
  - `nda_2.txt` → `Contract / Agreement` (`Done`)
  - `solar_nopii.txt` → `Meeting Notes` (`Done, check`)
- `GET /api/batches/{id}/download` ZIP `sorted_by_type/` entries:
  - `sorted_by_type/Invoice/inv_1.txt`
  - `sorted_by_type/Invoice/inv_2.txt`
  - `sorted_by_type/Contract _ Agreement/nda_1.txt`
  - `sorted_by_type/Contract _ Agreement/nda_2.txt`
  - `sorted_by_type/Meeting Notes/solar_nopii.txt`

---

## 2. Segregation by Cluster (BGE Embeddings) — **Partial**

### Code Evidence
- **Backend clustering (`BAAI/bge-small-en-v1.5`):**
  - `backend/app/core/clustering/category_discovery.py` → `discover_batch_categories` (line 114) embeds documents with `BAAI/bge-small-en-v1.5` and clusters them into named categories, persisted/served via `backend/app/api/routes_documents.py` → `get_batch_categories` (`GET /api/batches/{batch_id}/categories`, line 1671).
  - Cluster management endpoints exist in `routes_documents.py`: `rename_batch_category` (`POST .../categories/rename`, line 1706), `merge_batch_categories` (`POST .../categories/merge`, line 1724), and `split_batch_category` (`POST .../categories/split`, line 1742).
  - **Moving a file between groups:** There is **no** direct `move_file` endpoint; moving one file from cluster A to cluster B requires `split_batch_category` (extracting `file_ids` into a new category) followed by `merge_batch_categories`.
- **Frontend UI visibility gap:**
  - `frontend/src/App.tsx` still contains the `showCategoriesPanel` JSX block (lines 1985–2115) with `Open Docs`, `Rename`, `Merge`, `Split`, and `Re-cluster` controls.
  - However, `setShowCategoriesPanel` is **never called anywhere** in `App.tsx` (only initialized as `useState(false)` at line 106) because the **Discovered Categories** toggle button was removed from the toolbar. As a result, **users cannot currently open or see cluster groups in the UI**.

### Live Verification (`batch_id: 0ee7df3d-03af-4fbc-b3ca-c4041631ce28`)
- `GET /api/batches/{id}/categories` returned `embedding_model: "BAAI/bge-small-en-v1.5"` and 3 named clusters:
  - `cat_86a5590b`: `Invoice` (`2` files)
  - `cat_97c8bafe`: `Contract / Agreement` (`2` files)
  - `cat_1ff9033f`: `Discovered: Inspection / Result Passed` (`1` file)

---

## 3. Segregation by Personal Information — **Yes**

### Code Evidence
- **Backend PII extraction & cross-document entity association:**
  - `backend/app/api/routes_documents.py` → `get_batch_personal_details` (`GET /api/batches/{batch_id}/personal-details`, line 1552) computes per-file PII items, sets `none_found` (`len(items) == 0`), counts `files_with_personal_count`, and calls `associate_entities_across_batch` (`backend/app/core/extraction/entity_relationships.py`) to build `person_profiles` linking documents by individual.
- **Frontend Personal Information modal (`frontend/src/App.tsx`):**
  - Opened via **View Personal Information (N)** (line 1919), providing two tabs:
    1. **By Document** (`personalViewMode === 'files'`, lines 2321–2325): Explicitly separates `filesWithPersonal` (`fl.items.length > 0`) from `filesWithoutPersonal` (`fl.items.length === 0`), and groups extracted items by PII category (`Identity`, etc.) and by person when multiple individuals appear in one file.
    2. **By Individual (N)** (`personalViewMode === 'individuals'`, lines 2262–2295): Displays one card per `prof.display_name`, listing all associated documents (`prof.documents`), all linked personal items, and a `Needs Review` badge when identity conflicts/ambiguity are detected.

### Live Verification (`batch_id: 0ee7df3d-03af-4fbc-b3ca-c4041631ce28`)
- `GET /api/batches/{id}/personal-details` returned:
  - **By Document:** `inv_1.txt` (`4` items, `none_found=False`), `inv_2.txt` (`4` items, `none_found=False`), `nda_1.txt` (`2` items, `none_found=False`), `nda_2.txt` (`2` items, `none_found=False`), and `solar_nopii.txt` (`0` items, `none_found=True`).
  - **By Individual (`2` profiles):**
    - `Alice Mercer` → `['inv_1.txt', 'nda_1.txt']` (`4` items, `needs_review=False`)
    - `Bob Sterling` → `['inv_2.txt', 'nda_2.txt']` (`4` items, `needs_review=False`)
