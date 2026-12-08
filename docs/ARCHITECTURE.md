# DocIntel System Architecture

## 1. System Overview

**DocIntel** is an AI-powered Document Intelligence platform that ingests business documents (digital/scanned PDFs, JPG, PNG, multi-page TIFF, XLSX, XLS, CSV), extracts page-level text and tables, produces structured invoice JSON via an LLM (with a deterministic rules-based fallback), validates arithmetic and business rules, flags uncertain or erroneous records for human review, and indexes documents for keyword, semantic, and hybrid search.

### Core Design Principles
1. **Contract-First:** [API.md](file:///d:/Projects/Care%20guide%20assesment/docs/API.md) and `backend/app/core/schemas/` are the single source of truth.
2. **Never Invent Values:** Missing or uncertain fields are explicitly `null` with `status: "missing" | "uncertain"` and verified against source snippets.
3. **Exact Monetary Arithmetic:** All money and quantities use `Decimal` in Python and `NUMERIC(18,4)` in PostgreSQL, serialized as JSON strings.
4. **Observable State Machine:** Every status transition and pipeline step records a `processing_events` row with timing and metadata.
5. **Streaming Scale:** Large PDFs (~1000 pages) are never loaded monolithically into memory; pages are streamed and processed in parallel subtasks.

---

## 2. Component Diagram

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
    Extract -.->|"Optional API Key"| Gemini["Google Gemini API"]
```

---

## 3. End-to-End Data Flow

### 3.1 Document Lifecycle State Machine

```mermaid
stateDiagram-v2
    [*] --> uploaded: POST /api/v1/documents
    uploaded --> queued: Enqueue Celery task
    queued --> processing: Worker claims job
    processing --> extracted: Ingestion + LLM extraction succeed
    extracted --> validated: Validation rules + indexing complete
    validated --> needs_review: Error issues OR uncertain required field
    validated --> approved: Zero error issues & required fields found (or manual approve)
    needs_review --> approved: Reviewer corrects/resolves & approves
    uploaded --> failed: Enqueue error
    queued --> failed: Fatal broker/task error
    processing --> failed: Corrupt/Encrypted/OCR timeout/LLM invalid (after 3 retries)
    extracted --> failed: Validation/indexing fatal error (after 3 retries)
    failed --> queued: POST /reprocess or /reprocess-failed
```

Every transition validates against the allowed transition table and atomically writes a `processing_events` record.

### 3.2 Ingestion Flow (`backend/app/pipeline`)
1. **API Upload Gate:** Sniffs magic bytes (`filetype` / `python-magic`), verifies MIME allowlist (`application/pdf`, `image/jpeg`, `image/png`, `image/tiff`, `application/vnd.openxmlformats-officedocument.spreadsheetml.sheet`, `application/vnd.ms-excel`, `text/csv`), enforces `MAX_UPLOAD_MB` (default 50 MB) and empty-file checks, computes SHA-256, saves under `uploads/{uuid}`, creates `documents` row (`uploaded -> queued`), and enqueues the coordinator task.
2. **Type Routing:**
   - **PDF:** Opens via PyMuPDF (`fitz`) with page-count and memory guards. Per page: extracts digital text. If meaningful characters `< 20` or page is image-dominated, rasterizes that single page at 300 DPI and routes to OCR. Mixed digital + scanned pages are handled per page and tagged `method: "text" | "ocr"`.
   - **Images (JPG, PNG, Multi-page TIFF):** Iterates all TIFF frames (bounded by `MAX_TIFF_FRAMES`). Preprocesses via OpenCV (grayscale, OSD auto-rotation, deskew, denoise, adaptive threshold) and runs Tesseract OCR with a hard subprocess timeout. Computes mean word confidence; pages below `OCR_CONFIDENCE_THRESHOLD` are flagged `low_quality = true` (never dropped).
   - **Spreadsheets (XLSX, XLS, CSV):**
     - `XLSX`: `openpyxl.load_workbook(..., data_only=True, read_only=True)` (macros/`.xlsm` rejected).
     - `XLS`: `xlrd`.
     - `CSV`: Encoding sniffing (`utf-8`, `utf-8-sig`, `latin-1` fallback) and delimiter sniffing (`csv.Sniffer`).
     - Detects header row (first row with mostly non-empty string cells), drops fully empty rows/columns, and preserves sheet name, 1-based row index, and original cell values in `document_pages` for full traceability.
3. **Output Contract:** Produces a normalized `ParsedDocument` dataclass/model passed to Extraction; Extraction never reads raw files directly.

### 3.3 Extraction Flow (`backend/app/extraction`)
1. **Chunking for LLM:** Short documents run in one window; long documents are segmented by invoice boundary heuristics or bounded page windows (e.g., 5–10 pages per LLM call) so 1000-page PDFs never exceed context windows.
2. **Caching (`llm_cache`):** Computes SHA-256 over `(provider, model_name, prompt_version, normalized_chunk_text)` and returns cached JSON when present.
3. **Provider Interface (`LLMProvider`):**
   - **Gemini Provider:** Uses structured JSON mode / response schema when `GEMINI_API_KEY` is configured.
   - **Deterministic Rules Fallback:** Regex + layout heuristics for offline tests and keyless local demos.
4. **Anti-Hallucination Guardrails:**
   - Prompt explicitly forbids guessing, calculating, or inferring missing values.
   - Requires `{ "page": int, "snippet": str }` for every non-null field.
   - Code post-check verifies via fuzzy string matching that `source.snippet` exists in the referenced page's extracted text. If verification fails, the field's `value` is forced to `null` and `status` to `"uncertain"`.
   - Invalid JSON triggers one repair retry with the Pydantic validation error; a second failure marks the document `failed` with `LLM_INVALID_OUTPUT`.
5. **Arithmetic in Code:** Line totals, subtotals, and totals are never calculated by the LLM; they are extracted verbatim and verified in Python using `Decimal`.

### 3.4 Validation & Cross-Doc Verification (`backend/app/validation`)
Validation runs deterministically in Python over all extracted invoices in the document and produces `ValidationIssue` rows (`code`, `severity`, `field`, `message`, `details`):
- **Errors (block auto-approval, route to `needs_review`):**
  - `MISSING_FIELD` (required: `invoice_number`, `invoice_date`, `supplier_name`, `total`, `currency`)
  - `INVALID_NUMBER` (non-numeric, negative where disallowed, invalid decimal scale for currency)
  - `INVALID_DATE` (unparsable, before `2000-01-01`, or future-dated beyond tolerance)
  - `INVALID_CURRENCY` (not a valid ISO 4217 3-letter code)
  - `LINE_TOTAL_MISMATCH` (`|quantity * unit_price - line_total| > 0.01`)
  - `SUBTOTAL_MISMATCH` (`|sum(line_totals) - subtotal| > 0.01`)
  - `TOTAL_MISMATCH` (`|subtotal + tax - total| > 0.01`)
  - `CROSS_DOC_MISMATCH` (conflicting `total`, `invoice_date`, or `supplier_name` for matching `invoice_number` across documents)
- **Warnings (logged and surfaced, do not block approval alone):**
  - `DUPLICATE_INVOICE` (matching `supplier_name + invoice_number` or `supplier_name + invoice_date + total` in another document)
  - `LOW_CONFIDENCE` (required field confidence below `FIELD_CONFIDENCE_THRESHOLD`, or any required field `status == "uncertain"` triggers `needs_review`)

### 3.5 Indexing & Search (`backend/app/search`)
1. **Chunking & Embeddings:** Page text is split into overlapping semantic chunks (`~500` tokens/chars window with overlap), stored in `chunks`. PostgreSQL auto-computes `tsv` (`tsvector` generated column with GIN index). `EmbeddingProvider` (`all-MiniLM-L6-v2`) produces 384-d unit vectors indexed via `pgvector` HNSW (`vector_cosine_ops`).
2. **Search Modes (`GET /api/v1/search`):**
   - `keyword`: PostgreSQL `websearch_to_tsquery('english', q)` ranked by `ts_rank_cd` with `ts_headline` snippets.
   - `semantic`: Cosine similarity `1 - (embedding <=> query_vec)` using HNSW index.
   - `hybrid`: Combines keyword and semantic candidate sets via Reciprocal Rank Fusion (RRF) (`score = 1/(k + rank_kw) + 1/(k + rank_sem)`) and returns highlighted snippets plus component scores.

---

## 4. 1000-Page PDF Parallel Streaming Design

To process a ~1000-page PDF reliably within strict memory and time budgets:

```mermaid
sequenceDiagram
    participant API
    participant Redis
    participant Coord as Coordinator Task
    participant Pool as Celery Page Workers (group)
    participant Final as Chord Finalizer Task
    participant DB as PostgreSQL

    API->>Redis: Enqueue process_document(doc_id)
    Coord->>DB: Transition queued -> processing, set pages_total=N
    Coord->>DB: Bulk insert N document_pages (status=pending)
    Coord->>Redis: Dispatch Celery chord(group(process_page(doc_id, i) for i in 1..N), finalize_document(doc_id))
    par Page Workers (bounded batch/page memory)
        Pool->>Pool: Open single page i via PyMuPDF
        Pool->>Pool: Text >= 20 chars? Text : 300 DPI OCR + OpenCV
        Pool->>DB: Update document_pages[i], increment pages_done atomically
    end
    Final->>DB: Stream pages in bounded windows -> Extraction + Validation + Chunk Embedding
    Final->>DB: Transition extracted -> validated -> (needs_review | approved)
```

1. **Zero Full-Document Memory Load:** `process_page(doc_id, page_number)` opens the PDF handle, loads **only** page `page_number - 1`, extracts text or renders a single 300-DPI bitmap, saves a downscaled preview PNG to `pages/{doc_id}/{page_number}.png`, releases the pixmap immediately, and updates `document_pages`.
2. **Atomic Progress Tracking:** `UPDATE documents SET pages_done = pages_done + 1` (or `COUNT(*) FILTER (WHERE status IN ('completed','low_quality'))`) keeps `GET /api/v1/documents/{id}/status` accurate in real time without race conditions.
3. **Chunked Extraction & Embedding:** The chord callback iterates `document_pages` via keyset pagination (`WHERE page_number > last_page ORDER BY page_number LIMIT 10`), never loading all 1000 pages into Python memory simultaneously, and batches `sentence-transformers` encoding (e.g., `batch_size=32`).
4. **Time Budgets & Subprocess Timeouts:** Every OCR subprocess (`pytesseract`) enforces a per-page timeout (`OCR_PAGE_TIMEOUT_SEC`, e.g., 30s). A single timed-out page records `OCR_TIMEOUT` on that page or retries up to 3 times with exponential backoff without crashing the worker process.

---

## 5. Horizontal Scaling & Idempotency

- **Stateless API Tier:** FastAPI instances hold no local session state; scale `api` replicas behind a reverse proxy. Rate limiting state lives in Redis.
- **Horizontal Worker Tier:** Scale Celery worker processes (`--concurrency`) or containers (`docker compose up --scale worker=N`). All state is coordinated via PostgreSQL and Redis.
- **Idempotency Guarantees:**
  - `document_pages`: `UNIQUE (document_id, page_number)` with `ON CONFLICT DO UPDATE` makes page retries safe and duplicate-free.
  - `pages_done` synchronization: Computed from completed page rows or guarded by an idempotent page completion flag so retried page tasks never double-count.
  - `extractions`: `UNIQUE (document_id, invoice_index)` replaced cleanly on reprocessing; manual corrections are preserved in `corrections` history.
  - `chunks`: `UNIQUE (document_id, chunk_index)` upserted atomically per re-index run.
  - `llm_cache`: Deduplicates identical LLM prompts across retries and re-runs.
  - `reprocess`: Only transitions from `failed -> queued`, preventing duplicate concurrent pipelines on active documents.

---

## 6. Security Architecture

| Layer | Control |
|---|---|
| **Authentication** | `X-API-Key` header required on every route except `GET /health`; verified via `hmac.compare_digest`. Next.js proxy keeps secret off the browser. |
| **Upload Validation** | Magic-byte inspection (`filetype`/`python-magic`), strict MIME allowlist, `MAX_UPLOAD_MB` cap (default 50 MB), empty-file rejection, UUID disk filenames (original name stored only in DB metadata). |
| **Decompression & Parser Safety** | `PIL.Image.MAX_IMAGE_PIXELS` cap, `MAX_PDF_PAGES` & `MAX_TIFF_FRAMES` bounds, OCR subprocess timeouts, `openpyxl(..., data_only=True)` with `.xlsm` blocked, zero `eval`/`exec`/`pickle` usage on user input. |
| **Database & Injection** | Parameterized SQLAlchemy 2 queries exclusively; Pydantic v2 strict input validation on all bodies and query parameters (`limit <= 100`). |
| **Network & HTTP** | Explicit CORS allowlist from env, Redis-backed rate limiting on upload and search routes, security headers (`X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy`). |
| **Error Handling & Logging** | Uniform `{ "error": { "code", "message", "details" } }` envelope; zero stack traces leaked to clients; structured JSON logs tagged with `request_id` and stripped of secrets and raw document text. |

---

## 7. Risks & Mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| **LLM Hallucination / Fabricated Numbers** | Incorrect financial figures silently approved | Strict anti-hallucination prompt, required `source.snippet` fuzzy-verified against page text, arithmetic performed exclusively in Python, fallback to `null` + `uncertain` on mismatch. |
| **Degraded / Skewed Scans** | Missing fields or misread invoice totals | OpenCV preprocessing pipeline (OSD rotation, deskew, denoise, adaptive threshold), per-page confidence tracking, `low_quality` flag, `LOW_CONFIDENCE` validation warning. |
| **1000-Page PDF Worker OOM** | Worker container killed by OS OOM killer | Single-page PyMuPDF streaming, Celery `group`/`chord` fan-out, keyset-paginated extraction/embedding batches, explicit pixmap cleanup. |
| **External LLM Outage / Missing Key** | Pipeline stalls or evaluation cannot run | `LLMProvider` abstraction with deterministic rules-based fallback extractor; `llm_cache` eliminates redundant calls; bounded 3x exponential backoff retries. |
| **Zip Bombs / Malicious Spreadsheets** | CPU/disk exhaustion or macro execution | Magic-byte checks, pixel/frame/page limits, `.xlsm` blocked, `data_only=True`, OCR subprocess timeouts. |
| **Concurrent Duplicate Uploads** | Redundant processing or missed duplicate flags | SHA-256 stored & indexed on `documents`; `DUPLICATE_INVOICE` rule checks both `supplier+invoice_number` and `supplier+date+total` across documents. |
