# Architecture Decision Records (ADRs)

This document records the confirmed architectural decisions for **DocIntel** (AI-Powered Document Intelligence System), along with alternatives considered and rationale.

---

## ADR-001: Static API Key Authentication (`X-API-Key`)

- **Status:** Accepted
- **Date:** 2026-12-08
- **Context:** DocIntel exposes a REST API for uploading business documents, reading extracted invoices, applying manual corrections, and searching indexed text/vectors. The system runs as a single-tenant assessment stack via `docker compose up` with a Next.js frontend and automated test suites.
- **Decision:** Require a static API key passed in the `X-API-Key` HTTP header on **all routes** (including `/api/v1/*` and `/metrics`) **except** `GET /health`. The expected key is configured via the `API_KEY` environment variable and validated using constant-time comparison (`hmac.compare_digest`).
- **Alternatives Considered:**
  - *OAuth2 / JWT user accounts:* Adds user tables, login flows, token refresh, and password hashing without adding value to the core document-intelligence requirements (explicitly out of scope per `.agents/rules/00-agent-conduct.md`).
  - *Unauthenticated API:* Violates security rules in `.agents/rules/10-backend.md`.
- **Consequences:** Simple, zero-state auth middleware in FastAPI. Browser clients never hold `API_KEY` directly; instead, the Next.js server-side proxy injects it (see ADR-005).

---

## ADR-002: Background Processing with Celery + Redis

- **Status:** Accepted
- **Date:** 2026-12-08
- **Context:** Ingestion (PDF text/OCR, multi-frame TIFF, spreadsheets), LLM extraction, validation, and embedding generation are CPU/IO-intensive and can take seconds to minutes—especially for ~1000-page PDFs. The API must return `202 Accepted` immediately and report progress.
- **Decision:** Use **Celery** with **Redis** as broker and result backend, packaged in a single worker Docker image. Large PDFs use Celery `group` and `chord` primitives to fan out page-level parsing/OCR subtasks in parallel and trigger a finalization chord callback for chunked extraction, validation, and indexing. Tasks retry on transient errors with exponential backoff (`max_retries=3`), transitioning the document to `failed` with `error_code` and `error_message` after final failure.
- **Alternatives Considered:**
  - *arq (asyncio Redis queue):* Lightweight for simple async jobs, but lacks native `group`/`chord` workflow orchestration for streaming 1000-page fan-out/fan-in and integrates less cleanly with synchronous CPU-bound libraries (PyMuPDF, OpenCV, Tesseract, sentence-transformers).
  - *In-process FastAPI `BackgroundTasks`:* Blocks or dies on container restart, cannot scale across worker processes, and lacks retry/progress durability.
- **Consequences:** Reliable, horizontally scalable worker pool with native fan-out/fan-in and bounded retries. Requires a Redis container and Celery worker container in `docker-compose.yml`.

---

## ADR-003: Local Embeddings via `sentence-transformers/all-MiniLM-L6-v2` (384-d)

- **Status:** Accepted
- **Date:** 2026-12-08
- **Context:** DocIntel must support semantic and hybrid search over document chunks stored in PostgreSQL `pgvector`, while working reliably in offline/keyless test and demo environments.
- **Decision:** Standardize on `sentence-transformers/all-MiniLM-L6-v2` (384 dimensions) running locally in the worker/API behind an abstract `EmbeddingProvider` interface, stored in `chunks.embedding` as `vector(384)` with an HNSW cosine index (`vector_cosine_ops`).
- **Alternatives Considered:**
  - *Cloud embedding APIs (Gemini/OpenAI embeddings):* Fails without an API key, incurs network latency/rate limits during 1000-page chunk indexing, and complicates deterministic evaluation runs.
  - *Larger local models (e.g., 768-d or 1024-d):* Significantly higher RAM/CPU footprint inside Docker for marginal retrieval gains on invoice text.
- **Consequences:** Zero external cost, works offline/keyless, fast inference (~384 dims keeps HNSW index compact). Swapping models later requires updating the `EmbeddingProvider` implementation and vector dimension migration.

---

## ADR-004: Dual-Mode Cross-Document Verification

- **Status:** Accepted
- **Date:** 2026-12-08
- **Context:** Business workflows often have both an invoice PDF and another PDF (e.g., revised invoice or credit memo) or a tabular export (XLSX/XLS/CSV ledger) referencing the same invoice number. Discrepancies in totals, dates, or suppliers must be caught both automatically and on demand.
- **Decision:** Implement cross-document verification in two complementary ways:
  1. **Automatic during validation:** Whenever a document is validated, compare its extracted invoice(s) against existing extracted/validated documents sharing the same normalized `invoice_number` (or supplier + invoice number). Discrepancies emit a `CROSS_DOC_MISMATCH` validation issue.
  2. **Explicit endpoint (`POST /api/v1/cross-verify`):** Accepts `source_document_id` and `target_document_id` (plus configurable monetary `tolerance`), supporting **PDF-to-PDF** and **PDF-to-Excel/CSV** comparisons (matching PDF invoice fields against parsed spreadsheet rows).
- **Alternatives Considered:**
  - *Automatic check only:* Does not let an operator explicitly reconcile a specific PDF against a specific uploaded spreadsheet ledger on demand.
  - *Manual endpoint only:* Misses mismatches discovered asynchronously as documents arrive in the queue.
- **Consequences:** Covers both continuous pipeline integrity and interactive reconciliation workflows through one shared comparison engine.

---

## ADR-005: Frontend Integration via Next.js Server-Side Proxy + `openapi-typescript`

- **Status:** Accepted
- **Date:** 2026-12-08
- **Context:** The Next.js App Router frontend needs to call the FastAPI backend without exposing `API_KEY` in client-side JavaScript (`NEXT_PUBLIC_*`), and frontend TypeScript types must stay strictly synchronized with the backend contract without `any`.
- **Decision:**
  1. Route all browser API calls (including binary page images and multipart uploads) through a thin Next.js server-side Route Handler at `/api/proxy/[...path]`, which reads `BACKEND_URL` and `API_KEY` from server-only environment variables and forwards `X-API-Key` upstream.
  2. Generate TypeScript types directly from FastAPI's `/openapi.json` using `openapi-typescript` into a typed API client wrapper.
- **Alternatives Considered:**
  - *Direct browser-to-FastAPI calls with `NEXT_PUBLIC_API_KEY`:* Leaks the API key in the client bundle and browser network inspector.
  - *Hand-written TypeScript interfaces:* Drifts from Pydantic schemas and violates `.agents/rules/40-frontend-design.md`.
- **Consequences:** Secret stays server-side, single-origin cookies/CORS simplicity for the browser, and compile-time contract safety across frontend and backend.

---

## ADR-006: Monetary Precision (`Decimal` Serialized as Strings)

- **Status:** Accepted
- **Date:** 2026-12-08
- **Context:** Floating-point representations introduce rounding drift (e.g., `0.1 + 0.2 != 0.3`), which breaks line-item, subtotal, and total reconciliation checks.
- **Decision:** Store all monetary and quantity values in PostgreSQL as `NUMERIC(18,4)`, manipulate them in Python exclusively as `decimal.Decimal`, and serialize them in JSON responses as **strings** (e.g., `"1250.00"`) via Pydantic `PlainSerializer(..., when_used="json")`.
- **Alternatives Considered:**
  - *JSON numbers / Python `float`:* Violates `AGENTS.md` non-negotiables and risks precision loss in JavaScript (`Number`).
- **Consequences:** Exact arithmetic in validation (`tolerance = Decimal("0.01")`) and zero precision loss across API and UI boundaries.

---

## ADR-007: Shared Volume File Storage with UUID Keys

- **Status:** Accepted
- **Date:** 2026-12-08
- **Context:** The API container receives uploaded files and the Celery worker container reads them and writes rendered page PNGs, which the API later streams back to the UI.
- **Decision:** Mount a shared Docker volume (`/data/storage`) into both `api` and `worker` containers behind a simple storage service interface. Uploaded files are saved under a generated UUID path (`uploads/{uuid}`), never the user-supplied filename; rendered page previews are saved under `pages/{document_id}/{page_number}.png`.
- **Alternatives Considered:**
  - *Adding MinIO / S3 container:* Introduces another service not listed in the fixed stack (`api, worker, db, redis, web`).
  - *Storing raw binaries in PostgreSQL `BYTEA`:* Bloats database backups and memory usage on 1000-page PDFs.
- **Consequences:** Keeps the 5-container `docker-compose` topology simple and fast while preserving clean abstraction if object storage is needed later.
