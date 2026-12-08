# DocIntel Database Schema (PostgreSQL 16 + pgvector)

This document defines the relational, full-text, and vector database schema for **DocIntel**. All migrations are managed by Alembic (`backend/alembic`) using SQLAlchemy 2 models aligned 1:1 with this specification.

---

## 1. Entity-Relationship Diagram

```mermaid
erDiagram
    documents ||--o{ document_pages : "has pages/sheets"
    documents ||--o{ extractions : "produces invoices"
    documents ||--o{ validation_issues : "has issues"
    documents ||--o{ processing_events : "logs transitions"
    documents ||--o{ corrections : "tracks edits"
    documents ||--o{ chunks : "indexed for search"

    extractions ||--o{ line_items : "contains"
    extractions ||--o{ validation_issues : "flagged on"
    extractions ||--o{ corrections : "corrected via"

    documents {
        uuid id PK
        text filename
        text storage_path
        text mime_type
        bigint file_size_bytes
        char64 sha256
        text status
        int pages_total
        int pages_done
        text error_code
        text error_message
        text approved_by
        timestamptz approved_at
        timestamptz created_at
        timestamptz updated_at
    }

    document_pages {
        uuid id PK
        uuid document_id FK
        int page_number
        text status
        text method
        numeric ocr_confidence
        boolean low_quality
        text text_content
        text image_path
        text sheet_name
        jsonb metadata_json
        text error_code
        int duration_ms
        timestamptz created_at
    }

    extractions {
        uuid id PK
        uuid document_id FK
        int invoice_index
        text invoice_number
        date invoice_date
        text supplier_name
        text customer_name
        numeric subtotal
        numeric tax
        numeric total
        char3 currency
        jsonb fields_json
        text provider
        text model_name
        numeric overall_confidence
        boolean is_current
        timestamptz created_at
        timestamptz updated_at
    }

    line_items {
        uuid id PK
        uuid extraction_id FK
        int line_index
        text description
        numeric quantity
        numeric unit_price
        numeric line_total
        jsonb fields_json
        timestamptz created_at
    }

    validation_issues {
        uuid id PK
        uuid document_id FK
        uuid extraction_id FK
        text code
        text severity
        text field
        text message
        jsonb details
        boolean resolved
        timestamptz created_at
    }

    processing_events {
        uuid id PK
        uuid document_id FK
        text stage
        text from_status
        text to_status
        int page_number
        int duration_ms
        jsonb details
        timestamptz created_at
    }

    corrections {
        uuid id PK
        uuid document_id FK
        uuid extraction_id FK
        text field_path
        jsonb old_value
        jsonb new_value
        text corrected_by
        text reason
        timestamptz created_at
    }

    chunks {
        uuid id PK
        uuid document_id FK
        int page_number
        int chunk_index
        text content
        tsvector tsv
        vector384 embedding
        jsonb metadata_json
        timestamptz created_at
    }

    llm_cache {
        char64 cache_key PK
        text provider
        text model_name
        text prompt_version
        char64 input_sha256
        jsonb response_json
        timestamptz created_at
    }
```

---

## 2. PostgreSQL 16 + pgvector DDL

```sql
-- Extensions
CREATE EXTENSION IF NOT EXISTS pgcrypto;
CREATE EXTENSION IF NOT EXISTS vector;

-- 1. documents
CREATE TABLE documents (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    filename        TEXT NOT NULL,
    storage_path    TEXT NOT NULL UNIQUE,
    mime_type       TEXT NOT NULL,
    file_size_bytes BIGINT NOT NULL CHECK (file_size_bytes > 0),
    sha256          CHAR(64) NOT NULL,
    status          TEXT NOT NULL DEFAULT 'uploaded'
                    CHECK (status IN (
                        'uploaded', 'queued', 'processing', 'extracted',
                        'validated', 'needs_review', 'approved', 'failed'
                    )),
    pages_total     INTEGER NOT NULL DEFAULT 0 CHECK (pages_total >= 0),
    pages_done      INTEGER NOT NULL DEFAULT 0 CHECK (pages_done >= 0),
    error_code      TEXT NULL,
    error_message   TEXT NULL,
    approved_by     TEXT NULL,
    approved_at     TIMESTAMPTZ NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_documents_status     ON documents (status);
CREATE INDEX idx_documents_sha256     ON documents (sha256);
CREATE INDEX idx_documents_created_at ON documents (created_at DESC);

-- 2. document_pages
CREATE TABLE document_pages (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id     UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    page_number     INTEGER NOT NULL CHECK (page_number >= 1),
    status          TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'processing', 'completed', 'low_quality', 'failed')),
    method          TEXT NULL CHECK (method IN ('text', 'ocr', 'spreadsheet')),
    ocr_confidence  NUMERIC(5, 4) NULL CHECK (ocr_confidence >= 0 AND ocr_confidence <= 1),
    low_quality     BOOLEAN NOT NULL DEFAULT FALSE,
    text_content    TEXT NULL,
    image_path      TEXT NULL,
    sheet_name      TEXT NULL,
    metadata_json   JSONB NULL,
    error_code      TEXT NULL,
    duration_ms     INTEGER NULL CHECK (duration_ms >= 0),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_document_pages_doc_page UNIQUE (document_id, page_number)
);

CREATE INDEX idx_document_pages_document_id ON document_pages (document_id);

-- 3. extractions
CREATE TABLE extractions (
    id                 UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id        UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    invoice_index      INTEGER NOT NULL DEFAULT 0 CHECK (invoice_index >= 0),
    invoice_number     TEXT NULL,
    invoice_date       DATE NULL,
    supplier_name      TEXT NULL,
    customer_name      TEXT NULL,
    subtotal           NUMERIC(18, 4) NULL,
    tax                NUMERIC(18, 4) NULL,
    total              NUMERIC(18, 4) NULL,
    currency           CHAR(3) NULL,
    fields_json        JSONB NOT NULL,
    provider           TEXT NOT NULL,
    model_name         TEXT NULL,
    overall_confidence NUMERIC(5, 4) NULL CHECK (overall_confidence >= 0 AND overall_confidence <= 1),
    is_current         BOOLEAN NOT NULL DEFAULT TRUE,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_extractions_doc_invoice_idx UNIQUE (document_id, invoice_index)
);

CREATE INDEX idx_extractions_document_id
    ON extractions (document_id);
CREATE INDEX idx_extractions_supplier_invoice_num
    ON extractions (supplier_name, invoice_number);
CREATE INDEX idx_extractions_supplier_date_total
    ON extractions (supplier_name, invoice_date, total);
CREATE INDEX idx_extractions_invoice_number
    ON extractions (invoice_number)
    WHERE invoice_number IS NOT NULL;

-- 4. line_items
CREATE TABLE line_items (
    id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    extraction_id  UUID NOT NULL REFERENCES extractions(id) ON DELETE CASCADE,
    line_index     INTEGER NOT NULL CHECK (line_index >= 0),
    description    TEXT NULL,
    quantity       NUMERIC(18, 4) NULL,
    unit_price     NUMERIC(18, 4) NULL,
    line_total     NUMERIC(18, 4) NULL,
    fields_json    JSONB NOT NULL,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_line_items_extraction_idx UNIQUE (extraction_id, line_index)
);

CREATE INDEX idx_line_items_extraction_id ON line_items (extraction_id);

-- 5. validation_issues
CREATE TABLE validation_issues (
    id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id    UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    extraction_id  UUID NULL REFERENCES extractions(id) ON DELETE CASCADE,
    code           TEXT NOT NULL,
    severity       TEXT NOT NULL CHECK (severity IN ('error', 'warning')),
    field          TEXT NULL,
    message        TEXT NOT NULL,
    details        JSONB NULL,
    resolved       BOOLEAN NOT NULL DEFAULT FALSE,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_validation_issues_document_id
    ON validation_issues (document_id);
CREATE INDEX idx_validation_issues_extraction_id
    ON validation_issues (extraction_id);

-- 6. processing_events
CREATE TABLE processing_events (
    id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id  UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    stage        TEXT NOT NULL,
    from_status  TEXT NULL,
    to_status    TEXT NULL,
    page_number  INTEGER NULL,
    duration_ms  INTEGER NULL CHECK (duration_ms >= 0),
    details      JSONB NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_processing_events_doc_created
    ON processing_events (document_id, created_at ASC);

-- 7. corrections
CREATE TABLE corrections (
    id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id    UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    extraction_id  UUID NOT NULL REFERENCES extractions(id) ON DELETE CASCADE,
    field_path     TEXT NOT NULL,
    old_value      JSONB NULL,
    new_value      JSONB NULL,
    corrected_by   TEXT NOT NULL,
    reason         TEXT NULL,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_corrections_doc_created
    ON corrections (document_id, created_at DESC);

-- 8. chunks (Keyword FTS + 384-d pgvector)
CREATE TABLE chunks (
    id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id    UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    page_number    INTEGER NULL,
    chunk_index    INTEGER NOT NULL CHECK (chunk_index >= 0),
    content        TEXT NOT NULL,
    tsv            TSVECTOR GENERATED ALWAYS AS (to_tsvector('english', coalesce(content, ''))) STORED,
    embedding      VECTOR(384) NOT NULL,
    metadata_json  JSONB NULL,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_chunks_doc_chunk_idx UNIQUE (document_id, chunk_index)
);

CREATE INDEX idx_chunks_document_id ON chunks (document_id);
CREATE INDEX idx_chunks_tsv_gin     ON chunks USING GIN (tsv);
CREATE INDEX idx_chunks_embedding_hnsw
    ON chunks USING hnsw (embedding vector_cosine_ops);

-- 9. llm_cache
CREATE TABLE llm_cache (
    cache_key      CHAR(64) PRIMARY KEY,
    provider       TEXT NOT NULL,
    model_name     TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    input_sha256   CHAR(64) NOT NULL,
    response_json  JSONB NOT NULL,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_llm_cache_created_at ON llm_cache (created_at DESC);
```

---

## 3. Notes on Precision & JSONB Structure

1. **Monetary Precision (`NUMERIC(18,4)`):**
   - Columns `subtotal`, `tax`, `total`, `quantity`, `unit_price`, and `line_total` use `NUMERIC(18,4)` to support exact `Decimal` arithmetic without floating-point drift.
   - Inside `extractions.fields_json` and `line_items.fields_json`, amounts are stored as stringified decimals inside `{ "value": "1250.00", "confidence": 0.98, "source": { "page": 1, "snippet": "Total: $1,250.00" }, "status": "found" }`.
2. **Duplicate & Cross-Doc Lookups:**
   - `idx_extractions_supplier_invoice_num` supports `DUPLICATE_INVOICE` rule #1 (same supplier + invoice number).
   - `idx_extractions_supplier_date_total` supports `DUPLICATE_INVOICE` rule #2 (same supplier + invoice date + total).
   - `idx_extractions_invoice_number` supports fast `CROSS_DOC_MISMATCH` lookups across documents.
3. **Search Indexes:**
   - `idx_chunks_tsv_gin` accelerates PostgreSQL `websearch_to_tsquery('english', ...)` keyword search.
   - `idx_chunks_embedding_hnsw` (`vector_cosine_ops`) accelerates approximate nearest-neighbor cosine similarity over 384-dimensional `all-MiniLM-L6-v2` embeddings.
