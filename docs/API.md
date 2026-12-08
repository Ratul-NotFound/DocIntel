# DocIntel REST API Contract

**Base URL:** `/api/v1` (operational probes at `/health` and `/metrics`)  
**Content Type:** `application/json` (except `POST /api/v1/documents` `multipart/form-data`, `GET /api/v1/documents/{id}/pages/{n}/image` `image/png`, and `GET /metrics` `text/plain`)  
**Pydantic Schemas:** [`backend/app/core/schemas/`](file:///d:/Projects/Care%20guide%20assesment/backend/app/core/schemas/__init__.py)

> [!IMPORTANT]
> **Monetary & Numeric Precision:** All monetary amounts and quantities (`subtotal`, `tax`, `total`, `quantity`, `unit_price`, `line_total`, `tolerance`, `difference`) are represented in Python as `decimal.Decimal` and **serialized in JSON as strings** (e.g., `"1250.00"`), never JSON floats.

---

## 1. Authentication & Security Headers

- **Authentication:** Every endpoint **except** `GET /health` requires the `X-API-Key` header matching the server's `API_KEY` environment variable.
  - Missing or invalid `X-API-Key` returns `401 Unauthorized` with the standard error envelope.
- **Rate Limiting:** `POST /api/v1/documents` and `GET /api/v1/search` enforce Redis-backed rate limits (`429 Too Many Requests`).
- **Request Correlation:** Every response includes `X-Request-ID`.

---

## 2. Uniform Error Envelope

All `4xx` and `5xx` error responses use this exact JSON structure (no stack traces are ever returned to clients):

```json
{
  "error": {
    "code": "DOCUMENT_NOT_FOUND",
    "message": "Document 7c9e6679-7425-40de-944b-e07fc1f90ae7 was not found.",
    "details": {
      "document_id": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
      "request_id": "req_01JED8Z9K2"
    }
  }
}
```

### Standard Error Codes
| HTTP Status | `error.code` | Description |
|---|---|---|
| `400` | `VALIDATION_ERROR` / `EMPTY_FILE` / `INVALID_QUERY` | Malformed request, empty upload, or invalid parameter |
| `401` | `UNAUTHORIZED` | Missing or invalid `X-API-Key` |
| `404` | `DOCUMENT_NOT_FOUND` / `PAGE_NOT_FOUND` / `EXTRACTION_NOT_FOUND` | Requested resource does not exist |
| `409` | `INVALID_STATE_TRANSITION` / `VALIDATION_ERRORS_PRESENT` | Action invalid for current document status or unresolved errors |
| `413` | `FILE_TOO_LARGE` | File exceeds `MAX_UPLOAD_MB` (default 50 MB) |
| `415` | `UNSUPPORTED_TYPE` | Magic bytes do not match allowed PDF/image/spreadsheet types |
| `422` | `UNPROCESSABLE_ENTITY` | Pydantic schema validation failure |
| `429` | `RATE_LIMITED` | Rate limit exceeded |
| `500` | `INTERNAL_ERROR` | Unexpected server error (logged with `request_id`) |
| `503` | `SERVICE_UNAVAILABLE` | Dependency check failed on `/health` |

---

## 3. Document Status Enum

`uploaded` → `queued` → `processing` → `extracted` → `validated` → (`needs_review` | `approved`), plus `failed`.

---

## 4. Endpoints

### 4.1 `POST /api/v1/documents` — Upload Documents
Upload one or more business documents (`PDF`, `JPG`, `PNG`, `TIFF`, `XLSX`, `XLS`, `CSV`) as `multipart/form-data` under field name `files`. Files are validated by magic bytes, hashed (SHA-256), stored under UUID filenames, and enqueued for asynchronous processing.

- **Status Code:** `202 Accepted` (if at least one valid file is accepted; `400`/`413`/`415` if all submitted files fail upload validation)
- **Request:** `multipart/form-data` (`files`: one or more binary files)
- **Response (`202 Accepted`):**

```json
{
  "documents": [
    {
      "id": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
      "filename": "acme_invoice_2026_01.pdf",
      "mime_type": "application/pdf",
      "file_size_bytes": 245120,
      "sha256": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
      "status": "queued",
      "created_at": "2026-12-08T15:10:00Z"
    }
  ],
  "rejected": [
    {
      "filename": "macro.xlsm",
      "code": "UNSUPPORTED_TYPE",
      "message": "File type application/vnd.ms-excel.sheet.macroEnabled.12 is not allowed."
    }
  ]
}
```

---

### 4.2 `GET /api/v1/documents` — List Documents
Returns a paginated, filterable, sortable list of documents.

- **Query Parameters:**
  - `limit`: integer, `1..100` (default `20`)
  - `offset`: integer, `>= 0` (default `0`)
  - `status`: optional `DocumentStatus`
  - `mime`: optional string (exact MIME type or prefix e.g. `application/pdf`, `image/`)
  - `date_from`: optional ISO-8601 date (`YYYY-MM-DD`, inclusive lower bound on `created_at`)
  - `date_to`: optional ISO-8601 date (`YYYY-MM-DD`, inclusive upper bound on `created_at`)
  - `supplier`: optional string (case-insensitive substring match on extracted `supplier_name`)
  - `needs_review`: optional boolean (`true` filters `status = 'needs_review'`)
  - `sort`: optional enum (`created_at:desc` [default], `created_at:asc`, `total:desc`, `total:asc`, `invoice_date:desc`, `invoice_date:asc`, `filename:asc`, `filename:desc`)
- **Response (`200 OK`):**

```json
{
  "items": [
    {
      "id": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
      "filename": "acme_invoice_2026_01.pdf",
      "mime_type": "application/pdf",
      "file_size_bytes": 245120,
      "sha256": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
      "status": "needs_review",
      "pages_total": 2,
      "pages_done": 2,
      "supplier_name": "Acme Corp",
      "invoice_number": "INV-2026-0042",
      "invoice_date": "2026-11-15",
      "total": "1250.00",
      "currency": "USD",
      "error_issue_count": 1,
      "warning_issue_count": 0,
      "error_code": null,
      "created_at": "2026-12-08T15:10:00Z",
      "updated_at": "2026-12-08T15:10:08Z"
    }
  ],
  "total": 1,
  "limit": 20,
  "offset": 0
}
```

---

### 4.3 `GET /api/v1/documents/{id}` — Get Document Details
Returns full document metadata, progress, issue counts, and recent event summary.

- **Status Codes:** `200 OK`, `404 DOCUMENT_NOT_FOUND`
- **Response (`200 OK`):**

```json
{
  "id": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
  "filename": "acme_invoice_2026_01.pdf",
  "mime_type": "application/pdf",
  "file_size_bytes": 245120,
  "sha256": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
  "status": "needs_review",
  "pages_total": 2,
  "pages_done": 2,
  "error_code": null,
  "error_message": null,
  "approved_by": null,
  "approved_at": null,
  "extraction_count": 1,
  "error_issue_count": 1,
  "warning_issue_count": 0,
  "correction_count": 0,
  "created_at": "2026-12-08T15:10:00Z",
  "updated_at": "2026-12-08T15:10:08Z"
}
```

---

### 4.4 `GET /api/v1/documents/{id}/status` — Poll Processing Status
Lightweight status endpoint for upload progress bars and ~1000-page PDF progress tracking.

- **Status Codes:** `200 OK`, `404 DOCUMENT_NOT_FOUND`
- **Response (`200 OK`):**

```json
{
  "id": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
  "status": "processing",
  "pages_total": 1000,
  "pages_done": 420,
  "progress_pct": 42.0,
  "error_code": null,
  "error_message": null,
  "updated_at": "2026-12-08T15:11:12Z"
}
```

---

### 4.5 `GET /api/v1/documents/{id}/pages/{n}` — Get Page / Sheet Content
Returns extracted text, extraction method (`text` | `ocr` | `spreadsheet`), OCR confidence, `low_quality` flag, and image URL for 1-based page `n`.

- **Status Codes:** `200 OK`, `404 DOCUMENT_NOT_FOUND` / `PAGE_NOT_FOUND`
- **Response (`200 OK`):**

```json
{
  "id": "11111111-2222-3333-4444-555555555555",
  "document_id": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
  "page_number": 1,
  "status": "completed",
  "method": "ocr",
  "ocr_confidence": 0.9142,
  "low_quality": false,
  "text_content": "INVOICE #INV-2026-0042\nAcme Corp\nTotal: $1,250.00",
  "image_url": "/api/v1/documents/7c9e6679-7425-40de-944b-e07fc1f90ae7/pages/1/image",
  "sheet_name": null,
  "metadata": {
    "dpi": 300,
    "deskew_angle_deg": 0.4
  },
  "error_code": null,
  "duration_ms": 640
}
```

---

### 4.6 `GET /api/v1/documents/{id}/pages/{n}/image` — Get Rendered Page Image
Streams the rendered PNG image for 1-based page `n` (PDF rasterization or preprocessed image).

- **Status Codes:** `200 OK` (`image/png`), `404 DOCUMENT_NOT_FOUND` / `PAGE_NOT_FOUND` (if page or image file is absent, e.g., spreadsheets)

---

### 4.7 `GET /api/v1/documents/{id}/extraction` — Get Extractions, Validation Issues & History
Returns all extracted invoices for the document (`extractions`), validation issues, processing events, and human correction history.

- **Status Codes:** `200 OK`, `404 DOCUMENT_NOT_FOUND`
- **Response (`200 OK`):**

```json
{
  "document_id": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
  "status": "needs_review",
  "extractions": [
    {
      "id": "99999999-8888-7777-6666-555555555555",
      "document_id": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
      "invoice_index": 0,
      "provider": "gemini",
      "model_name": "gemini-2.5-flash",
      "overall_confidence": 0.94,
      "invoice_number": {
        "value": "INV-2026-0042",
        "confidence": 0.99,
        "source": { "page": 1, "snippet": "INVOICE #INV-2026-0042", "sheet_name": null, "row_index": null },
        "status": "found"
      },
      "invoice_date": {
        "value": "2026-11-15",
        "confidence": 0.97,
        "source": { "page": 1, "snippet": "Date: 2026-11-15", "sheet_name": null, "row_index": null },
        "status": "found"
      },
      "supplier_name": {
        "value": "Acme Corp",
        "confidence": 0.98,
        "source": { "page": 1, "snippet": "Acme Corp", "sheet_name": null, "row_index": null },
        "status": "found"
      },
      "customer_name": {
        "value": "CareGuide Inc",
        "confidence": 0.95,
        "source": { "page": 1, "snippet": "Bill To: CareGuide Inc", "sheet_name": null, "row_index": null },
        "status": "found"
      },
      "subtotal": {
        "value": "1000.00",
        "confidence": 0.96,
        "source": { "page": 1, "snippet": "Subtotal: $1,000.00", "sheet_name": null, "row_index": null },
        "status": "found"
      },
      "tax": {
        "value": "250.00",
        "confidence": 0.93,
        "source": { "page": 1, "snippet": "Tax: $250.00", "sheet_name": null, "row_index": null },
        "status": "found"
      },
      "total": {
        "value": "1250.00",
        "confidence": 0.99,
        "source": { "page": 1, "snippet": "Total: $1,250.00", "sheet_name": null, "row_index": null },
        "status": "found"
      },
      "currency": {
        "value": "USD",
        "confidence": 0.99,
        "source": { "page": 1, "snippet": "Currency: USD", "sheet_name": null, "row_index": null },
        "status": "found"
      },
      "line_items": [
        {
          "line_index": 0,
          "description": {
            "value": "Cloud Hosting",
            "confidence": 0.95,
            "source": { "page": 1, "snippet": "Cloud Hosting 2 $500.00 $1,000.00", "sheet_name": null, "row_index": null },
            "status": "found"
          },
          "quantity": {
            "value": "2",
            "confidence": 0.95,
            "source": { "page": 1, "snippet": "Cloud Hosting 2 $500.00 $1,000.00", "sheet_name": null, "row_index": null },
            "status": "found"
          },
          "unit_price": {
            "value": "500.00",
            "confidence": 0.95,
            "source": { "page": 1, "snippet": "Cloud Hosting 2 $500.00 $1,000.00", "sheet_name": null, "row_index": null },
            "status": "found"
          },
          "line_total": {
            "value": "1000.00",
            "confidence": 0.95,
            "source": { "page": 1, "snippet": "Cloud Hosting 2 $500.00 $1,000.00", "sheet_name": null, "row_index": null },
            "status": "found"
          }
        }
      ],
      "created_at": "2026-12-08T15:10:06Z",
      "updated_at": "2026-12-08T15:10:06Z"
    }
  ],
  "validation_issues": [
    {
      "id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
      "extraction_id": "99999999-8888-7777-6666-555555555555",
      "code": "TOTAL_MISMATCH",
      "severity": "error",
      "field": "total",
      "message": "Subtotal (1000.00) + Tax (250.00) does not equal Total (1200.00).",
      "details": { "expected": "1250.00", "actual": "1200.00" },
      "resolved": false,
      "created_at": "2026-12-08T15:10:07Z"
    }
  ],
  "events": [
    {
      "id": "bbbbbbbb-cccc-dddd-eeee-ffffffffffff",
      "stage": "extract",
      "from_status": "processing",
      "to_status": "extracted",
      "page_number": null,
      "duration_ms": 1420,
      "details": { "provider": "gemini", "cache_hit": false },
      "created_at": "2026-12-08T15:10:06Z"
    }
  ],
  "corrections": []
}
```

---

### 4.8 `PATCH /api/v1/documents/{id}/extraction` — Apply Manual Corrections
Applies one or more field edits to an extracted invoice, records immutable `corrections` audit entries (`field_path`, `old_value`, `new_value`, `corrected_by`, `reason`), and re-runs validation.

- **Status Codes:** `200 OK`, `404 DOCUMENT_NOT_FOUND` / `EXTRACTION_NOT_FOUND`, `422 UNPROCESSABLE_ENTITY`
- **Request (`CorrectionRequest`):**

```json
{
  "extraction_id": "99999999-8888-7777-6666-555555555555",
  "invoice_index": 0,
  "corrected_by": "reviewer@example.com",
  "reason": "Corrected total after checking scanned page 1",
  "corrections": [
    {
      "field_path": "total",
      "value": "1250.00"
    },
    {
      "field_path": "line_items[0].unit_price",
      "value": "500.00"
    }
  ]
}
```

- **Response (`200 OK` - `CorrectionResponse`):** Returns the updated `extraction`, refreshed `validation_issues`, `applied_corrections`, and updated document `status`.

```json
{
  "document_id": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
  "status": "validated",
  "extraction": { "...": "InvoiceExtractionSchema" },
  "validation_issues": [],
  "applied_corrections": [
    {
      "id": "cccccccc-dddd-eeee-ffff-000000000000",
      "extraction_id": "99999999-8888-7777-6666-555555555555",
      "field_path": "total",
      "old_value": "1200.00",
      "new_value": "1250.00",
      "corrected_by": "reviewer@example.com",
      "reason": "Corrected total after checking scanned page 1",
      "created_at": "2026-12-08T15:15:00Z"
    }
  ]
}
```

---

### 4.9 `POST /api/v1/documents/{id}/approve` — Approve Document
Transitions a document in `validated` or `needs_review` status to `approved` and writes a `processing_events` row. Fails with `409 Conflict` (`VALIDATION_ERRORS_PRESENT`) if unresolved `error`-severity issues remain (unless `force=true` is explicitly provided). Warnings alone never block approval.

- **Status Codes:** `200 OK`, `404 DOCUMENT_NOT_FOUND`, `409 INVALID_STATE_TRANSITION` / `VALIDATION_ERRORS_PRESENT`
- **Request (`ApproveDocumentRequest`, optional body):**

```json
{
  "approved_by": "reviewer@example.com",
  "force": false,
  "notes": "Verified against vendor PDF."
}
```

- **Response (`200 OK`):**

```json
{
  "id": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
  "status": "approved",
  "approved_by": "reviewer@example.com",
  "approved_at": "2026-12-08T15:16:00Z"
}
```

---

### 4.10 `POST /api/v1/documents/{id}/reprocess` — Reprocess Failed Document
Re-enqueues a document in `failed` status (`failed -> queued`). Returns `409 Conflict` (`INVALID_STATE_TRANSITION`) if the document is not currently `failed`.

- **Status Codes:** `202 Accepted`, `404 DOCUMENT_NOT_FOUND`, `409 INVALID_STATE_TRANSITION`
- **Response (`202 Accepted`):**

```json
{
  "id": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
  "status": "queued",
  "task_id": "celery-task-uuid-1234"
}
```

---

### 4.11 `POST /api/v1/documents/reprocess-failed` — Bulk Reprocess Failed Documents
Re-enqueues all `failed` documents (or a subset specified in `document_ids`).

- **Status Codes:** `202 Accepted`
- **Request (optional JSON body):**

```json
{
  "document_ids": null
}
```

- **Response (`202 Accepted`):**

```json
{
  "enqueued_count": 3,
  "document_ids": [
    "7c9e6679-7425-40de-944b-e07fc1f90ae7",
    "8d0f7780-8536-51ef-a55c-f18gd2g01bf8",
    "9e1g8891-9647-62f0-b66d-g29he3h12cg9"
  ]
}
```

---

### 4.12 `GET /api/v1/search` — Keyword, Semantic & Hybrid Search
Searches indexed document chunks using PostgreSQL FTS (`keyword`), `pgvector` cosine similarity (`semantic`), or Reciprocal Rank Fusion (`hybrid`).

- **Query Parameters:**
  - `q`: string, required, `min_length=1`
  - `mode`: `keyword` | `semantic` | `hybrid` (default `hybrid`)
  - `status`: optional `DocumentStatus`
  - `supplier`: optional string
  - `date_from`: optional ISO-8601 date
  - `date_to`: optional ISO-8601 date
  - `limit`: integer `1..100` (default `20`)
  - `offset`: integer `>= 0` (default `0`)
- **Response (`200 OK`):**

```json
{
  "query": "Acme Cloud Hosting",
  "mode": "hybrid",
  "items": [
    {
      "document_id": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
      "filename": "acme_invoice_2026_01.pdf",
      "status": "approved",
      "page_number": 1,
      "chunk_index": 0,
      "snippet": "Acme Corp ... Cloud Hosting 2 $500.00 $1,000.00",
      "score": 0.0328,
      "keyword_score": 0.7421,
      "semantic_score": 0.8194,
      "supplier_name": "Acme Corp",
      "invoice_number": "INV-2026-0042",
      "total": "1250.00",
      "currency": "USD"
    }
  ],
  "total": 1,
  "limit": 20,
  "offset": 0
}
```

---

### 4.13 `GET /api/v1/review-queue` — List Documents Needing Review
Returns paginated documents strictly in `needs_review` status along with top validation issues for keyboard-driven review.

- **Query Parameters:**
  - `limit`: integer `1..100` (default `20`)
  - `offset`: integer `>= 0` (default `0`)
  - `sort`: `created_at:asc` (default) | `created_at:desc`
- **Response (`200 OK`):**

```json
{
  "items": [
    {
      "id": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
      "filename": "acme_invoice_2026_01.pdf",
      "supplier_name": "Acme Corp",
      "invoice_number": "INV-2026-0042",
      "invoice_date": "2026-11-15",
      "total": "1250.00",
      "currency": "USD",
      "error_issue_count": 1,
      "warning_issue_count": 0,
      "top_issues": [
        {
          "id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
          "extraction_id": "99999999-8888-7777-6666-555555555555",
          "code": "TOTAL_MISMATCH",
          "severity": "error",
          "field": "total",
          "message": "Subtotal (1000.00) + Tax (250.00) does not equal Total (1200.00).",
          "details": { "expected": "1250.00", "actual": "1200.00" },
          "resolved": false,
          "created_at": "2026-12-08T15:10:07Z"
        }
      ],
      "created_at": "2026-12-08T15:10:00Z"
    }
  ],
  "total": 1,
  "limit": 20,
  "offset": 0
}
```

---

### 4.14 `POST /api/v1/cross-verify` — Cross-Document Verification
Compares a `source_document_id` (e.g., an invoice PDF) against a `target_document_id` (another PDF or an Excel/CSV ledger) on invoice number, supplier, date, and totals within a monetary `tolerance`.

- **Status Codes:** `200 OK`, `404 DOCUMENT_NOT_FOUND`, `409 INVALID_STATE_TRANSITION` (if source or target has no parsed/extracted data yet)
- **Request (`CrossVerifyRequest`):**

```json
{
  "source_document_id": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
  "target_document_id": "22222222-3333-4444-5555-666666666666",
  "tolerance": "0.01",
  "match_on": ["invoice_number"]
}
```

- **Response (`200 OK` - `CrossVerifyResponse`):**

```json
{
  "source_document_id": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
  "target_document_id": "22222222-3333-4444-5555-666666666666",
  "target_kind": "spreadsheet",
  "status": "mismatched",
  "comparisons": [
    {
      "invoice_number": "INV-2026-0042",
      "source_invoice_index": 0,
      "target_location": "sheet:Invoices,row:14",
      "matched": false,
      "discrepancies": [
        {
          "code": "CROSS_DOC_MISMATCH",
          "severity": "error",
          "field": "total",
          "source_value": "1250.00",
          "target_value": "1200.00",
          "difference": "50.00",
          "message": "Total differs by 50.00 between source invoice and target row."
        }
      ]
    }
  ],
  "summary": {
    "total_checked": 1,
    "matched_count": 0,
    "mismatched_count": 1,
    "missing_in_target_count": 0
  }
}
```

---

### 4.15 `GET /health` — Health Check (Unauthenticated)
Checks connectivity to PostgreSQL, Redis, and active Celery workers. Does **not** require `X-API-Key`.

- **Status Codes:** `200 OK` (healthy) or `503 Service Unavailable` (degraded)
- **Response (`200 OK`):**

```json
{
  "status": "ok",
  "version": "0.1.0",
  "checks": {
    "database": { "status": "ok", "latency_ms": 2.4, "detail": null },
    "redis": { "status": "ok", "latency_ms": 1.1, "detail": null },
    "worker": { "status": "ok", "latency_ms": 15.0, "detail": "1 worker online" }
  }
}
```

---

### 4.16 `GET /metrics` — Operational Metrics
Requires `X-API-Key`. Returns Prometheus text exposition format (`text/plain; version=0.0.4; charset=utf-8`) by default, or JSON (`MetricsResponse`) when `format=json` is passed.

- **Exposed Metrics:**
  - `docintel_documents_total{status=...}`
  - `docintel_processing_duration_seconds` (histogram/summary by stage)
  - `docintel_pages_processed_total{method=...}`
  - `docintel_validation_issues_total{code=...,severity=...}`
  - `docintel_llm_cache_hits_total` / `docintel_llm_cache_misses_total`
