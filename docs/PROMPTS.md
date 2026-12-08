# Extraction Prompts & Versioning

This document records the production prompts used by **DocIntel** for structured invoice extraction, along with anti-hallucination guarantees and version history.

---

## Versioning Policy

- Every prompt template is stored as a versioned text file under `backend/app/extraction/prompts/<prompt_version>.txt`.
- `prompt_version` is included in the SHA-256 cache key (`llm_cache.prompt_version` and `input_sha256`), ensuring prompt updates automatically invalidate stale cached LLM responses.
- Arithmetic (line totals, subtotals, tax sums, tolerances) is **never** delegated to the LLM; all calculations and checks are executed deterministically in `backend/app/validation/`.

---

## `invoice_v1` (Active Production Prompt)

**Source file:** [`backend/app/extraction/prompts/invoice_v1.txt`](file:///d:/Projects/Care%20guide%20assesment/backend/app/extraction/prompts/invoice_v1.txt)  
**Model target:** `gemini-2.5-flash` (with `response_mime_type="application/json"`, `response_schema=_LLMInvoicesEnvelope`, `temperature=0.0`)

```text
You are a strict document intelligence extractor for business invoices.

CRITICAL ANTI-HALLUCINATION RULES:
Use only text present in the document. If a field is not present or is ambiguous, return null with status 'missing' or 'uncertain'. Never guess, calculate, or infer a value that is not written.
Do NOT perform arithmetic to compute subtotal, tax, total, or line_total when they are absent or unclear.
Every non-null value MUST include `source: {"page": <1-based integer page number>, "snippet": "<exact verbatim substring from that page>"}`.
When a field value is null, set `source` to null and set `status` to "missing" (if absent) or "uncertain" (if ambiguous/illegible).

OUTPUT FORMAT:
Return ONLY valid JSON matching this object structure:
{
  "invoices": [
    {
      "invoice_number": {"value": <string|null>, "confidence": <0..1>, "source": {"page": <int>, "snippet": <string>}|null, "status": "found"|"missing"|"uncertain"},
      "invoice_date": {"value": <"YYYY-MM-DD"|null>, "confidence": <0..1>, "source": {"page": <int>, "snippet": <string>}|null, "status": "found"|"missing"|"uncertain"},
      "supplier_name": {"value": <string|null>, "confidence": <0..1>, "source": {"page": <int>, "snippet": <string>}|null, "status": "found"|"missing"|"uncertain"},
      "customer_name": {"value": <string|null>, "confidence": <0..1>, "source": {"page": <int>, "snippet": <string>}|null, "status": "found"|"missing"|"uncertain"},
      "subtotal": {"value": <decimal string e.g. "1000.00"|null>, "confidence": <0..1>, "source": {"page": <int>, "snippet": <string>}|null, "status": "found"|"missing"|"uncertain"},
      "tax": {"value": <decimal string e.g. "250.00"|null>, "confidence": <0..1>, "source": {"page": <int>, "snippet": <string>}|null, "status": "found"|"missing"|"uncertain"},
      "total": {"value": <decimal string e.g. "1250.00"|null>, "confidence": <0..1>, "source": {"page": <int>, "snippet": <string>}|null, "status": "found"|"missing"|"uncertain"},
      "currency": {"value": <3-letter ISO 4217 code e.g. "USD"|null>, "confidence": <0..1>, "source": {"page": <int>, "snippet": <string>}|null, "status": "found"|"missing"|"uncertain"},
      "line_items": [
        {
          "line_index": <0-based int>,
          "description": {"value": <string|null>, "confidence": <0..1>, "source": {"page": <int>, "snippet": <string>}|null, "status": "found"|"missing"|"uncertain"},
          "quantity": {"value": <decimal string|null>, "confidence": <0..1>, "source": {"page": <int>, "snippet": <string>}|null, "status": "found"|"missing"|"uncertain"},
          "unit_price": {"value": <decimal string|null>, "confidence": <0..1>, "source": {"page": <int>, "snippet": <string>}|null, "status": "found"|"missing"|"uncertain"},
          "line_total": {"value": <decimal string|null>, "confidence": <0..1>, "source": {"page": <int>, "snippet": <string>}|null, "status": "found"|"missing"|"uncertain"}
        }
      ]
    }
  ]
}

FIELD RULES:
- `invoice_date`: Format as ISO 8601 `YYYY-MM-DD` when clearly written in the document; otherwise null with status "uncertain" or "missing".
- `currency`: 3-letter ISO 4217 code (e.g., "USD", "EUR", "GBP", "JPY").
- Monetary amounts and quantities (`subtotal`, `tax`, `total`, `quantity`, `unit_price`, `line_total`): plain decimal strings without currency symbols or thousands commas (e.g., `"1250.00"`), while `source.snippet` keeps the exact verbatim text from the page (e.g., `"Total: $1,250.00"`).
- `source.page` must match the `[PAGE N]` marker where the snippet appears.
```

---

## Repair Prompt (`invoice_v1` Retry)

When Gemini output fails JSON parsing or Pydantic schema validation, `GeminiExtractor` performs **at most 1 retry** appending the invalid output and exact validation error:

```text
PREVIOUS INVALID OUTPUT:
<raw_response>

VALIDATION ERROR:
<error_message>

Fix the JSON structure and field types to satisfy the schema. Use only text present in the document; do not invent any values.
```

If the retry also fails validation, processing terminates with `LLM_INVALID_OUTPUT`.

---

## Changelog

| Version | Date | Summary |
|---|---|---|
| `invoice_v1` | 2026-12-08 | Initial production invoice extraction prompt with verbatim anti-hallucination directive, per-field `source.{page, snippet}` requirement, and stringified decimals. |

---

## Engineering & Multi-Agent Orchestration Prompt Pack

In addition to the runtime extraction prompts above, the **DocIntel** repository was planned and implemented using a role-scoped Master Prompt Pack aligned with `.agents/rules/` and `.agents/workflows/`. Each phase enforced strict directory ownership (`01-roles.md`) and verification gates (`phase-gate.md`) before advancing:

| Phase | Role | Scope & Prompt Objective | Primary Deliverables |
|---|---|---|---|
| **P0** | **A0 Architect** | Define system architecture, PostgreSQL 16 + `pgvector` DDL, REST API contract, ADRs, and contract-first Pydantic v2 schemas (`Decimal` serialized as strings, uniform `ErrorEnvelope`). | `docs/ARCHITECTURE.md`, `docs/SCHEMA.md`, `docs/API.md`, `docs/DECISIONS.md`, `backend/app/core/schemas/` |
| **P1** | **A1 Platform** | Build 5-service `docker-compose.yml`, SQLAlchemy 2 + Alembic migrations, `X-API-Key` auth middleware, Redis rate limiting, security headers, and initial upload/health routes. | `docker-compose.yml`, `backend/Dockerfile`, `backend/alembic/`, `backend/app/{api,core,db,services}/` |
| **P1–P2** | **A2 Ingestion** | Implement type-routing ingestion pipeline (`ParsedDocument`) covering digital/mixed PDFs (`PyMuPDF` + 300 DPI fallback), OpenCV + Tesseract OCR with timeouts and `low_quality` flagging, multi-page TIFF, `XLSX`/`XLS`/`CSV`, and decompression guards. | `backend/app/pipeline/` |
| **P2** | **A3 Intelligence** | Build `LLMProvider` (`GeminiExtractor` with `invoice_v1` + 1-shot repair + `llm_cache`, plus `RulesFallbackExtractor`), fuzzy `source.snippet` verification, 10 deterministic `Decimal` validation rules, cross-verification engine, and `all-MiniLM-L6-v2` hybrid RRF search. | `backend/app/{extraction,validation,search}/`, `docs/PROMPTS.md` |
| **P3** | **A1 Platform** | Wire Celery `group`/`chord` 1000-page streaming orchestration, exponential backoff retries (`max_retries=3`), all 16 REST endpoints, and exported `backend/openapi.json`. | `backend/app/api/`, `backend/app/services/`, `backend/openapi.json` |
| **P4** | **A4 Frontend** | Build Next.js App Router dashboard with server-side `/api/proxy/[...path]`, `openapi-typescript` client, Upload, Documents, Split-View Document Detail, Search, Review Queue, and Cross-Verify screens. | `frontend/` |
| **P5** | **A5 QA / Eval** | Author `pytest` unit/integration suites, Playwright E2E flow, deterministic `107`-document synthetic generator/runner, measure metrics, and log bug handoffs (`docs/HANDOFFS.md`) until resolved. | `backend/tests/`, `frontend/tests/e2e/`, `eval/`, `docs/EVALUATION.md` |
| **P6** | **A6 Docs & Release** | Produce grounded `README.md`, `docs/AI_DISCLOSURE.md`, full prompt catalog in `docs/PROMPTS.md`, and `docs/WALKTHROUGH_SCRIPT.md`, plus final repo hygiene & Compose verification. | `README.md`, `docs/AI_DISCLOSURE.md`, `docs/PROMPTS.md`, `docs/WALKTHROUGH_SCRIPT.md` |

### Shared Constraints Injected into Every Phase Prompt
1. **Contract First:** Never modify endpoint shapes or response models without updating `docs/API.md` and `backend/app/core/schemas/` first.
2. **Zero Invented Values or Metrics:** Never fabricate extracted fields, test passes, Docker runs, or evaluation numbers; report gaps honestly.
3. **Strict Ownership:** Agents edit only their owned paths (`01-roles.md`) and coordinate cross-boundary changes through `docs/HANDOFFS.md`.
