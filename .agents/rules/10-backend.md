# Backend rules

- Layering: route -> service -> repository. Routes contain no business logic. Services never import FastAPI.
- Every endpoint has Pydantic request and response models, correct status codes, and pagination (`limit`, `offset`, max 100).
- Uploads: validate by content (magic bytes via `filetype` or `python-magic`), not by extension. Enforce max size (default 50 MB per file, configurable) and an allowlist of types. Store files under a generated UUID name, never the user-supplied name. Keep the original filename only as metadata.
- Background jobs: the API only enqueues. OCR, PDF parsing and LLM calls run in the worker. Jobs are idempotent and retry with exponential backoff (max 3). After the final failure, status becomes `failed` with `error_code` and `error_message`; reprocess re-enqueues failed jobs only.
- Status machine: `uploaded -> queued -> processing -> extracted -> validated -> (needs_review | approved)`; plus `failed`. Invalid transitions raise an error. Each transition writes a `processing_events` row.
- Large PDFs (about 1000 pages): process per page in parallel subtasks, store per-page text and per-page status, expose page-level progress (`pages_done / pages_total`). Never load the full document into memory at once; stream pages.
- Errors: one error envelope `{ "error": { "code", "message", "details" } }`. No stack traces to clients. Log with request ID.
- Security: parameterized queries only (SQLAlchemy), CORS allowlist from env, API key or JWT on all routes except `/health`, rate limiting on upload and search, security headers, no `eval`/`pickle` on user data, disable formula evaluation and macros when reading spreadsheets (`openpyxl` `data_only=True`, never `.xlsm` execution), zip-bomb and decompression-size guards for TIFF/PDF, timeouts on OCR subprocesses.
- Logging is structured JSON. Never log document contents or secrets.
