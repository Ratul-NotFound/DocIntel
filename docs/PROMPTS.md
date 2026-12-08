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
