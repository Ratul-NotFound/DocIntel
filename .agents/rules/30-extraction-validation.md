# Extraction and validation rules

## Output schema (per document, one or more invoices)
Each field is an object: `{ "value": <string|number|null>, "confidence": 0-1, "source": { "page": int, "snippet": string } | null, "status": "found" | "missing" | "uncertain" }`.
Fields: invoice_number, invoice_date (ISO 8601), supplier_name, customer_name, subtotal, tax, total, currency (ISO 4217), line_items[] (description, quantity, unit_price, line_total, each with the same wrapper).

## Anti-hallucination
- The prompt must say: "Use only text present in the document. If a field is not present or is ambiguous, return null with status 'missing' or 'uncertain'. Never guess, calculate, or infer a value that is not written."
- Require a `source.snippet` for every non-null value. Post-check in code that the snippet actually appears in the page text (fuzzy match). If it does not, set the value to `null`, status `uncertain`.
- Use JSON mode / response schema. On invalid JSON, retry once with the validation error; then mark the document `failed` with `LLM_INVALID_OUTPUT`.
- Chunk long documents by invoice boundary or by page; never send 1000 pages in one call. Cache LLM responses by content hash.
- Do the arithmetic in code, never in the LLM.

## Validation rules (each produces an issue with `code`, `severity`, `field`, `message`)
- MISSING_FIELD (required: invoice_number, invoice_date, supplier_name, total, currency)
- INVALID_NUMBER (non-numeric, negative where not allowed, more than 2 decimals unless currency allows)
- INVALID_DATE (unparsable, future-dated beyond tolerance, or before 2000)
- INVALID_CURRENCY (not ISO 4217)
- LINE_TOTAL_MISMATCH (quantity * unit_price vs line_total, tolerance 0.01)
- SUBTOTAL_MISMATCH (sum of line totals vs subtotal)
- TOTAL_MISMATCH (subtotal + tax vs total)
- DUPLICATE_INVOICE (same supplier + invoice_number, or same supplier + date + total)
- LOW_CONFIDENCE (any required field below threshold)
- CROSS_DOC_MISMATCH (PDF vs PDF or PDF vs spreadsheet row with the same invoice number but different totals or dates)
A document goes to `needs_review` if there is any `error` issue or any required field is `uncertain`. Warnings alone do not block approval.
