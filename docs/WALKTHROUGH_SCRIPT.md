# DocIntel Live Demo & Walkthrough Script (5–7 Minutes)

This script guides a live technical walkthrough of **DocIntel**, covering architecture, Docker Compose startup, multi-format document ingestion, human-in-the-loop review and correction, hybrid search, cross-document verification, and measured test/evaluation evidence.

---

## Pre-Flight Checklist (Before Recording / Presenting)

1. Confirm `.env` exists (`cp .env.example .env`) and sample files are ready (`eval/dataset/digital_pdf/`, `eval/dataset/spreadsheets/`, `eval/dataset/images/`, `eval/dataset/edge_cases/`).
2. Ensure Docker Desktop is running (or local backend + Next.js server are booted) and verify `GET http://localhost:8000/health` returns `200 OK` (`database`, `redis`, `worker` all `ok`).
3. Open browser to `http://localhost:3000` alongside a terminal window.

---

## Segment 1: Architecture & `docker compose up` (~1 min)

**Goal:** Show how the 5-service topology boots cleanly from a clean clone without external secrets.

1. Show `docker-compose.yml` and `.env.example` briefly in the editor/terminal:
   - Point out the 5 services: `db` (`pgvector/pgvector:pg16`), `redis` (`redis:7-alpine`), `api` (FastAPI + Alembic migrations), `worker` (Celery + PyMuPDF + OpenCV/Tesseract + `all-MiniLM-L6-v2`), and `web` (Next.js App Router).
   - Point out that `GEMINI_API_KEY` is optional—when unset, `RulesFallbackExtractor` runs deterministically; `API_KEY` stays server-side inside Next.js's `/api/proxy/[...path]` route handler.
2. Run in terminal:
   ```bash
   docker compose up --build
   ```
3. Run a quick health check:
   ```bash
   curl -s http://localhost:8000/health
   ```
   Show `200 OK` without `X-API-Key`, and verify `curl -s http://localhost:8000/api/v1/documents` returns `401 UNAUTHORIZED` (`{ "error": { "code", "message", "details" } }`).

---

## Segment 2: Multi-Format Upload & Live Processing Progress (~1.5 min)

**Goal:** Demonstrate magic-byte validation, mixed file types, failure handling, and real-time status polling.

1. Navigate to **`/upload`** in the sidebar (**Upload**).
2. Drag and drop a mixed batch into the upload dropzone:
   - A clean digital invoice PDF (`eval/dataset/digital_pdf/digital_pdf_001.pdf`)
   - An arithmetic-error edge-case PDF (`eval/dataset/edge_cases/edge_total_mismatch.pdf`)
   - A multi-sheet spreadsheet (`eval/dataset/spreadsheets/sheet_001.xlsx`) or CSV (`sheet_006.csv`)
   - A degraded/rotated image (`eval/dataset/images/img_001.png` or `.tiff`)
   - A corrupt/empty file (`eval/dataset/edge_cases/edge_corrupt_pdf.pdf`)
3. Watch the live queue list poll `/api/v1/documents/{id}/status`:
   - Clean digital PDF & spreadsheet transition `queued -> processing -> extracted -> validated -> approved`.
   - The mismatched PDF transitions to **`Needs Review`**.
   - The corrupt PDF fails cleanly with `CORRUPT_FILE` without crashing the worker.
4. Click **`/documents`** (**Documents**) to show status filters, MIME/supplier filters, sorting, and the bulk **Reprocess Failed** action.

---

## Segment 3: Split-View Inspection, Correction & Approval (~1.5 min)

**Goal:** Highlight the core reviewer workflow, anti-hallucination provenance, `Decimal` validation, and immutable audit history.

1. Navigate to **`/review-queue`** (**Review Queue**) — mention keyboard navigation (`j`/`k` or Arrow keys, `Enter` to open).
2. Open the flagged `TOTAL_MISMATCH` invoice into **`/documents/[id]`** (**Document Detail**):
   - **Left pane:** Rendered page PNG viewer (`/api/v1/documents/{id}/pages/1/image`) with page selector and extraction method/confidence badge.
   - **Right pane:** Extracted header fields (`invoice_number`, `invoice_date`, `supplier_name`, `subtotal`, `tax`, `total`, `currency`) and line items table with confidence indicators.
   - Hover/click a field's **Source** indicator to show the exact `{ page, snippet }` citation verified against the page text.
   - Inspect the **Validation Issues** panel showing `TOTAL_MISMATCH` (`severity: error`, expected vs actual).
3. Correct the `total` field to match `subtotal + tax`, enter a correction reason (e.g., `"Corrected total after verifying page 1"`), and click **Save Corrections**.
   - Point out that `PATCH /api/v1/documents/{id}/extraction` re-runs validation immediately (`All validation checks passed`).
4. Switch to the **History** tab:
   - Show the **Corrections Audit Log** (`field_path`, `old_value`, `new_value`, `corrected_by`, `reason`, timestamp) and the **Processing Events** timeline (`uploaded -> queued -> processing -> extracted -> validated`).
5. Click **Approve Document** and confirm status transitions to **`Approved`**.

---

## Segment 4: Keyword, Semantic & Hybrid Search + Cross-Verify (~1 min)

**Goal:** Show single-DB PostgreSQL FTS + `pgvector` HNSW hybrid RRF search and cross-document reconciliation.

1. Navigate to **`/search`** (**Search**):
   - Search a vendor or line-item phrase (e.g., `"Cloud Hosting"` or the supplier name from Segment 3).
   - Toggle between **Keyword** (PostgreSQL `websearch_to_tsquery` + `ts_headline`), **Semantic** (384-d `all-MiniLM-L6-v2` cosine similarity), and **Hybrid** (Reciprocal Rank Fusion showing combined `score`, `keyword_score`, and `semantic_score`).
   - Click **Open** on a result card to jump straight to the matching page in `/documents/[id]`.
2. Navigate to **`/cross-verify`** (**Cross-Verify**):
   - Select a source invoice PDF (e.g., `edge_cross_src_pdf.pdf`) and target CSV ledger (`edge_cross_tgt_csv.csv`), keep `tolerance = "0.01"` and `match_on = ["invoice_number"]`, and submit.
   - Show the `CROSS_DOC_MISMATCH` result highlighting the exact `source_value`, `target_value`, `difference`, and target location (`sheet:...,row:...`).

---

## Segment 5: Tests, Playwright E2E & Measured Evaluation (~1 min)

**Goal:** Close with concrete, verified test and benchmark evidence.

1. Run or show backend tests and frontend checks:
   ```bash
   cd backend && pytest -q
   cd frontend && npm run lint && npm run typecheck && npx playwright test
   ```
   - Cite `62 passed` in `pytest -q`, zero ESLint/TypeScript errors, and the Playwright E2E flow (`upload -> review -> correct -> approve -> search`).
2. Show `eval/reports/eval_latest.json` and `docs/EVALUATION.md`:
   - `107`-document synthetic dataset (`105` processable + `2` negative fixtures, `seed=42`).
   - `65/65` non-OCR documents succeeded (`1.0000` header accuracy and line-item F1 across `67` invoices; `10/10` validation detection; `1/1` duplicate; `1/1` cross-doc; `p50 = 48.047 ms/doc`).
   - Call out honestly that `40` OCR documents failed locally with `OCR_ENGINE_UNAVAILABLE` because `tesseract` was absent on the Windows host (`tesseract_available: false`), and inside Docker (`docker compose run --rm api python -m eval.scripts.run_eval`) Tesseract is bundled for full OCR benchmarking.
