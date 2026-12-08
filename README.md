# DocIntel — AI-Powered Document Intelligence System

**DocIntel** is an end-to-end document intelligence platform that ingests business documents (`PDF`, `JPG`, `PNG`, multi-page `TIFF`, `XLSX`, `XLS`, `CSV`), extracts page-level text and tables, produces structured invoice JSON via an LLM (with a deterministic rules-based fallback), validates arithmetic and business rules using exact `Decimal` arithmetic, flags uncertain or erroneous records for human review, and indexes every page for keyword, semantic, and hybrid search.

---

## Key Capabilities

- **Multi-Format Ingestion (`backend/app/pipeline/`)**:
  - **Digital & Mixed PDFs:** Per-page text extraction via PyMuPDF (`fitz`); pages with `< 20` meaningful characters or image-heavy layouts are rasterized at 300 DPI and routed to OCR individually (`method: "text" | "ocr"`).
  - **Images & Multi-Page TIFF:** Iterates all TIFF frames with decompression pixel/frame guards, OpenCV preprocessing (grayscale, OSD auto-rotation, deskew, denoise, adaptive thresholding), Tesseract OCR with per-page subprocess timeout (`OCR_TIMEOUT_SECONDS`), and `low_quality` flagging below `OCR_LOW_QUALITY_THRESHOLD`.
  - **Spreadsheets:** `XLSX` (`openpyxl` with `data_only=True`, `.xlsm` macros blocked), `XLS` (`xlrd`), and `CSV` (encoding and delimiter sniffing across `utf-8`, `utf-8-sig`, `latin-1`), preserving sheet name and 1-based row traceability.
  - **1000-Page PDF Parallel Streaming:** Celery `group`/`chord` fan-out processes one page per task without loading full PDFs into memory, tracking atomic `pages_done / pages_total` progress and chunking downstream extraction/embedding batches.
- **Anti-Hallucination Structured Extraction (`backend/app/extraction/`)**:
  - `LLMProvider` interface with **Google Gemini** (`gemini-2.5-flash` structured JSON mode + 1-shot schema repair retry) when `GEMINI_API_KEY` is set, and **deterministic `RulesFallbackExtractor`** for keyless local demos and automated tests.
  - Prompt-level anti-hallucination directives, mandatory `{ "page", "snippet" }` provenance, fuzzy snippet verification against source page text (setting unverified values to `null` with `status: "uncertain"`), and SHA-256 `llm_cache` deduplication.
- **Deterministic Validation & Cross-Verification (`backend/app/validation/`)**:
  - All monetary values use Python `Decimal` and PostgreSQL `NUMERIC(18,4)` (serialized as JSON strings).
  - **10 Validation Rules:** `MISSING_FIELD`, `INVALID_NUMBER`, `INVALID_DATE`, `INVALID_CURRENCY`, `LINE_TOTAL_MISMATCH`, `SUBTOTAL_MISMATCH`, `TOTAL_MISMATCH`, `DUPLICATE_INVOICE`, `LOW_CONFIDENCE`, and `CROSS_DOC_MISMATCH`.
  - **Dual-Mode Cross-Verification:** Automatic `CROSS_DOC_MISMATCH` checks during validation plus on-demand `POST /api/v1/cross-verify` for **PDF-to-PDF** and **PDF-to-spreadsheet** (`XLSX`/`XLS`/`CSV`) reconciliation within configurable `Decimal` tolerance.
- **Keyword, Semantic & Hybrid RRF Search (`backend/app/search/`)**:
  - Single PostgreSQL 16 + `pgvector` store combining `tsvector` GIN full-text search (`websearch_to_tsquery`), local 384-d `sentence-transformers/all-MiniLM-L6-v2` embeddings with HNSW cosine index, and Reciprocal Rank Fusion (`hybrid`).
- **Operations Web UI (`frontend/`)**:
  - Next.js App Router + TypeScript + Tailwind + TanStack Query with server-side API proxy (`/api/proxy/[...path]`), `openapi-typescript` generated types, and 5 core operational screens: Upload, Documents, Document Detail Split View, Search, Review Queue, plus Cross-Verify.

---

## Architecture

```mermaid
flowchart TB
    User["User / Reviewer Browser"] --> Web["Next.js Web UI (App Router + Tailwind + TanStack Query)"]
    Web --> Proxy["Next.js Server Proxy (/api/proxy/[...path])<br/>Injects X-API-Key"]
    Proxy --> API["FastAPI REST API<br/>Auth + Rate Limit + Validation"]

    API --> DB[("PostgreSQL 16 + pgvector<br/>Relational + FTS GIN + HNSW")]
    API --> Redis[("Redis<br/>Broker + Result Backend + Rate Limits")]
    API --> Storage[("Shared Storage Volume<br/>UUID Uploads & Page PNGs")]

    Redis --> Worker["Celery Worker(s)<br/>group/chord Orchestration"]
    Worker --> DB
    Worker --> Storage

    subgraph WorkerPipeline["Worker Processing Modules"]
        Ingest["Ingestion Pipeline<br/>PyMuPDF, OpenCV+Tesseract, pandas/openpyxl/xlrd"]
        Extract["Extraction Service<br/>LLMProvider (Gemini / Rules Fallback) + llm_cache"]
        Validate["Validation Engine<br/>10 Rules + Cross-Doc Check"]
        Embed["Embedding & Chunking<br/>sentence-transformers/all-MiniLM-L6-v2 (384-d)"]
    end

    Worker --> WorkerPipeline
    Extract -.->|"Optional GEMINI_API_KEY"| Gemini["Google Gemini API"]
```

For full details, see [ARCHITECTURE.md](docs/ARCHITECTURE.md), [SCHEMA.md](docs/SCHEMA.md), and [DECISIONS.md](docs/DECISIONS.md).

---

## Quick Start

Requires Docker and Docker Compose. Runs cleanly without a Gemini API key (defaults to `RulesFallbackExtractor`).

```bash
git clone https://github.com/Ratul-NotFound/DocIntel.git docintel
cd docintel
cp .env.example .env
docker compose up --build
```

Once the 5 services (`db`, `redis`, `api`, `worker`, `web`) are healthy:
- **Web UI:** http://localhost:3000
- **API & Swagger Docs:** http://localhost:8000/docs (health probe at http://localhost:8000/health)

> [!NOTE]
> On Windows/PowerShell, use `Copy-Item .env.example .env` instead of `cp .env.example .env`. Docker Desktop on Windows requires WSL2 or Hyper-V virtualization enabled to start containers.

---

## Environment Variables

All configuration is loaded from environment variables (`.env.example` -> `.env`). Never commit `.env` or real API keys.

| Variable | Default (`.env.example`) | Purpose |
|---|---|---|
| `POSTGRES_USER` | `docintel` | PostgreSQL database user |
| `POSTGRES_PASSWORD` | `docintel` | PostgreSQL database password |
| `POSTGRES_DB` | `docintel` | PostgreSQL database name |
| `DATABASE_URL` | `postgresql+psycopg://docintel:docintel@db:5432/docintel` | SQLAlchemy 2 / Alembic connection string |
| `REDIS_URL` | `redis://redis:6379/0` | Redis URL used for API rate limiting |
| `CELERY_BROKER_URL` | `redis://redis:6379/0` | Celery task broker URL |
| `CELERY_RESULT_BACKEND` | `redis://redis:6379/1` | Celery task & chord result backend URL |
| `API_KEY` | `change-me-in-local-env` | Static key required in `X-API-Key` header (and injected by Next.js server proxy) |
| `CORS_ALLOW_ORIGINS` | `http://localhost:3000` | Comma-separated allowed CORS origins |
| `UPLOAD_DIR` | `/data/uploads` | Shared storage path for UUID uploads and rendered page PNGs |
| `MAX_UPLOAD_MB` | `50` | Maximum allowed file size per uploaded file (MB) |
| `GEMINI_API_KEY` | *(empty)* | Optional Google Gemini API key; when empty, `RulesFallbackExtractor` runs |
| `OCR_TIMEOUT_SECONDS` | `30` | Hard per-page Tesseract OCR subprocess timeout (seconds) |
| `OCR_LOW_QUALITY_THRESHOLD` | `60` | Minimum OCR mean confidence (`0`–`100`) before flagging `low_quality = true` |
| `CONFIDENCE_THRESHOLD` | `0.75` | Minimum required-field confidence before raising `LOW_CONFIDENCE` |
| `EMBEDDING_MODEL` | `sentence-transformers/all-MiniLM-L6-v2` | Local 384-d embedding model identifier |
| `RATE_LIMIT_UPLOAD_PER_MIN` | `30` | Per-minute Redis rate limit on `POST /api/v1/documents` |
| `RATE_LIMIT_SEARCH_PER_MIN` | `60` | Per-minute Redis rate limit on `GET /api/v1/search` |

In `docker-compose.yml`, the `web` service also receives `BACKEND_URL=http://api:8000` for server-side proxying.

---

## REST API Overview

Contract source of truth: [docs/API.md](docs/API.md) and `backend/app/core/schemas/`.
- **Auth:** Every endpoint except `GET /health` requires the `X-API-Key` header (`hmac.compare_digest`).
- **Errors:** All `4xx`/`5xx` responses return `{ "error": { "code", "message", "details" } }` with `X-Request-ID`.
- **Money:** All monetary and quantity values are `Decimal` serialized as strings (e.g., `"1250.00"`).

| Method & Path | Purpose | Status Codes |
|---|---|---|
| `POST /api/v1/documents` | Upload `PDF`/`JPG`/`PNG`/`TIFF`/`XLSX`/`XLS`/`CSV` (`multipart/form-data` `files`) | `202`, `400`, `413`, `415`, `429` |
| `GET /api/v1/documents` | Paginated, filterable, sortable document list (`limit <= 100`) | `200`, `401`, `422` |
| `GET /api/v1/documents/{id}` | Full document metadata, counts, and status | `200`, `404` |
| `GET /api/v1/documents/{id}/status` | Lightweight progress polling (`pages_done`, `pages_total`, `progress_pct`) | `200`, `404` |
| `GET /api/v1/documents/{id}/pages/{n}` | Page/sheet text, method, OCR confidence, `low_quality` flag | `200`, `404` |
| `GET /api/v1/documents/{id}/pages/{n}/image` | Stream rendered PNG preview (`image/png`) | `200`, `404` |
| `GET /api/v1/documents/{id}/extraction` | Extracted invoices, validation issues, events, corrections | `200`, `404` |
| `PATCH /api/v1/documents/{id}/extraction` | Save manual field corrections, write audit log, re-validate | `200`, `404`, `422` |
| `POST /api/v1/documents/{id}/approve` | Transition `validated`/`needs_review` to `approved` (blocks errors unless `force=true`) | `200`, `404`, `409` |
| `POST /api/v1/documents/{id}/reprocess` | Re-enqueue a `failed` document (`failed -> queued`) | `202`, `404`, `409` |
| `POST /api/v1/documents/reprocess-failed` | Bulk re-enqueue all or selected `failed` documents | `202` |
| `GET /api/v1/search` | Search chunks (`mode=keyword\|semantic\|hybrid`) with filters & RRF scores | `200`, `422`, `429` |
| `GET /api/v1/review-queue` | Paginated `needs_review` queue with top validation issues | `200` |
| `POST /api/v1/cross-verify` | Compare source PDF vs target PDF or XLSX/XLS/CSV ledger | `200`, `404`, `409` |
| `GET /health` | Unauthenticated DB + Redis + Celery worker health probe | `200`, `503` |
| `GET /metrics` | Prometheus text exposition (`format=json` supported) | `200`, `401` |

---

## Testing, Linting & Evaluation Commands

### Docker Compose (Recommended Full Stack)

```bash
# Backend unit & integration tests
docker compose run --rm api pytest -q

# Backend lint & format check
docker compose run --rm api ruff check . && docker compose run --rm api ruff format --check .

# Frontend lint & typecheck
docker compose run --rm web npm run lint && docker compose run --rm web npm run typecheck

# Full 107-document evaluation suite (includes Tesseract OCR in container)
docker compose run --rm api python -m eval.scripts.run_eval
```

### Local Host Verification

```bash
# Backend tests & formatting (from backend/)
pytest -q
ruff check . && ruff format --check .

# Frontend checks & Playwright E2E (from frontend/)
npm run lint && npm run typecheck
npx playwright test

# Regenerate synthetic dataset & run evaluation (from repo root)
python -m eval.scripts.generate_dataset
python -m eval.scripts.run_eval
```

---

## Evaluation Summary (Measured)

All figures below are directly measured from [`eval/reports/eval_latest.json`](eval/reports/eval_latest.json) (commit `d72d02f`, dataset v`1.0.0` with `seed=42`, `107` total documents: `105` processable + `2` negative failure fixtures, `RulesFallbackExtractor`, `all-MiniLM-L6-v2` embeddings, Windows 11 host with `tesseract_available: false`). Full report in [docs/EVALUATION.md](docs/EVALUATION.md).

| Metric | Measured Value | Scope / Notes |
|---|---|---|
| Processable Documents Succeeded | `65 / 105` (`61.90%`) | `100.00%` (`65/65`) of non-OCR docs (`40` digital PDFs, `15` spreadsheets, `10` non-OCR edge cases) |
| Processable Documents Failed | `40 / 105` (`38.10%`) | All `40` (`20` scanned PDFs + `20` images) returned `OCR_ENGINE_UNAVAILABLE` due to `tesseract_available: false` on local Windows host |
| Negative Test Expected Failures | `2 / 2` (`100.00%`) | `CORRUPT_FILE` (`1`) and `EMPTY_FILE` (`1`) matched expected `error_code` |
| Header Exact & Tolerance (`±0.01`) Accuracy | `1.0000` | Evaluated across `67` non-OCR invoices (`523` TP, `0` FP, `0` FN) |
| Line-Item Precision / Recall / F1 | `1.0000` | `138` TP, `0` FP, `0` FN across `67` non-OCR invoices |
| Validation Detection Rate | `10 / 10` (`1.0000`) | All `10` injected error codes caught across `9` injected error documents |
| Duplicate Detection | `1 / 1` (`1.0000`) | `edge_duplicate` matched `digital_pdf_001` (`DUPLICATE_INVOICE`) |
| Cross-Doc Mismatch Detection | `1 / 1` (`1.0000`) | `edge_cross_src_pdf` vs `edge_cross_tgt_csv` caught `CROSS_DOC_MISMATCH` (`$2,384.64` vs `$2,334.64`) |
| Clean Docs w/ False-Positive Errors | `1 / 56` (`1.79%`) | `edge_cross_tgt_csv` flagged `DUPLICATE_INVOICE` against paired PDF `edge_cross_src_pdf` |
| End-to-End Processing Latency | `p50 = 48.047 ms/doc`, `p95 = 87.223 ms/doc` | `65` docs / `75` pages (`ingest` p50 `4.222 ms`, `extract` p50 `2.092 ms`, `validate` p50 `0.168 ms`, `index` p50 `41.258 ms`) |
| OCR Word Accuracy / WER | `null` (not measured locally) | `tesseract_available: false` on local Windows host; run inside Docker `api` container to measure |

---

## Design Decisions & Known Limitations

Key architectural trade-offs are documented in [docs/DECISIONS.md](docs/DECISIONS.md):
- **ADR-001:** Static `X-API-Key` auth (`hmac.compare_digest`) on all routes except `GET /health`; Next.js server-side proxy (`ADR-005`) keeps `API_KEY` off the browser.
- **ADR-002:** Celery + Redis with `group`/`chord` page-level fan-out/fan-in and bounded retries (`max_retries=3`).
- **ADR-003:** Local 384-d `sentence-transformers/all-MiniLM-L6-v2` embeddings in PostgreSQL `pgvector` HNSW so semantic/hybrid search runs offline without external keys.
- **ADR-004:** Dual-mode cross-document verification (automatic `CROSS_DOC_MISMATCH` + interactive `POST /api/v1/cross-verify`).
- **ADR-006 & ADR-007:** Exact `Decimal` monetary math serialized as strings, and shared-volume UUID file storage (`/data/uploads`).

### Known Limitations
1. **Local Windows Host Missing Tesseract & Docker WSL2:** On the evaluation host, `tesseract` was not installed (`tesseract_available: false`), so the `40` OCR documents in `eval/reports/eval_latest.json` failed with `OCR_ENGINE_UNAVAILABLE` and OCR word accuracy/WER is `null`. Docker Compose builds `backend/Dockerfile` with `tesseract-ocr` and `tesseract-ocr-eng` included, but requires WSL2/Hyper-V enabled to boot containers on Windows.
2. **Cross-Document Ledger Duplicate Overlap (`1 / 56`):** Because duplicate detection compares all non-failed extractions regardless of source document kind, uploading an accounting ledger CSV containing a row for an already-ingested invoice PDF emits a `DUPLICATE_INVOICE` warning on the ledger document (`edge_cross_tgt_csv`).
3. **Keyless Baseline Scope:** `eval_latest.json` ran with `GEMINI_API_KEY` unset (`RulesFallbackExtractor`) on deterministic synthetic templates (`seed=42`); arbitrary unseen real-world layouts should be evaluated with `GEMINI_API_KEY` configured.

---

## Security Notes

- **Secrets:** Never commit `.env` or real API keys. Only `.env.example` is tracked; `API_KEY` is injected server-side by `frontend/src/app/api/proxy/[...path]/route.ts`.
- **Upload & Parser Safety:** Magic-byte sniffing (`filetype`), MIME allowlist, `MAX_UPLOAD_MB` cap, UUID disk storage paths, `.xlsm` macro rejection (`openpyxl(..., data_only=True)`), `PIL.Image.MAX_IMAGE_PIXELS` decompression bomb guard, `MAX_PDF_PAGES`/`MAX_TIFF_FRAMES` limits, and hard OCR subprocess timeouts.
- **Database & Logging:** Parameterized SQLAlchemy 2 queries only, Pydantic v2 input validation, Redis rate limiting, security response headers (`X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy`), and structured JSON logs without secrets or raw document text.
