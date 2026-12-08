# DocIntel Evaluation Report

All metrics below are directly measured from running the DocIntel pipeline (`eval/scripts/run_eval.py`) against the committed synthetic dataset (`eval/dataset/manifest.json`) and recorded in [`eval/reports/eval_latest.json`](../eval/reports/eval_latest.json). No numbers are estimated or extrapolated.

## 1. Run Metadata & Environment

| Attribute | Measured Value |
|---|---|
| Run Timestamp (UTC) | `2026-12-08T15:48:30.328959+00:00` |
| Git Commit | `87227a71b664ba37189713be1bbc2d40bd2e9ef0` (`87227a7`) |
| Dataset Version / Seed | `1.0.0` / `seed=42` |
| Dataset Size | `107` total documents (`105` processable + `2` negative failure fixtures, `6.09 MB`) |
| OS / Python | `Windows-11-10.0.26300-SP0` / Python `3.12.10` |
| Hardware | `Intel64 Family 6 Model 186 Stepping 3, GenuineIntel` (`8` logical CPUs) |
| Extractor Mode | `RulesFallbackExtractor` (`provider=rules_fallback`, `model=deterministic-rules-v1`) |
| Embedding Model | `sentence-transformers/all-MiniLM-L6-v2` (384-d) |
| Tesseract Binary Available | `false` (`tesseract` not on PATH in local Windows host) |

### Dataset Composition (`107` Documents)

| Category | Count | Details |
|---|---|---|
| `digital_pdf` | `40` | Varied invoice templates (`standard_table`, `modern_pipe`, `multipage_two_page`, `qty_x`, `unlabeled_supplier`), currencies (`USD`, `EUR`, `GBP`, `JPY`), with/without tax |
| `scanned_pdf` | `20` | Rasterized PDFs with no text layer and synthetic degradations (`mild_scan`, `noisy_skew`, `blur_scan`) |
| `images` | `20` | `8` PNG, `8` JPG, `4` multi-page 2-page TIFF (`clean`, `rotated` 5.5°–11.5°, `blurred`, `noisy`), with `reference_ocr_text` |
| `spreadsheets` | `15` | `5` multi-sheet `.xlsx` (including empty-sheet skip and 2-sheet multi-invoice) + `10` `.csv` (`,`, `;`, `\t`; `utf-8`, `utf-8-sig`, `latin-1`) |
| `edge_cases` | `12` | Missing fields (`2`), line/subtotal/total math errors (`2`), invalid dates (`2`), invalid currency (`1`), duplicate invoice (`1`), PDF-vs-CSV cross-doc pair (`2`), corrupt PDF (`1`), empty 0-byte PDF (`1`) |

---

## 2. Pipeline Success, Failure Rates & Negative Tests

| Metric | Measured Value |
|---|---|
| Total Documents | `107` |
| Processable Documents | `105` |
| Processable Succeeded | `65` (`61.90%`) |
| Processable Failed | `40` (`38.10%`) |
| Negative Test Expected Failures | `2 / 2` (`100.00%` matched expected `error_code`) |

### Failure Breakdown by `error_code`

| `error_code` | Count | Scope / Explanation |
|---|---|---|
| `OCR_ENGINE_UNAVAILABLE` | `40` | `20` `scanned_pdf` + `20` `images` failed cleanly because `tesseract` binary is absent on the local Windows host (`tesseract_available: false`). |
| `CORRUPT_FILE` | `1` | Expected negative test (`edge_corrupt_pdf.pdf`). |
| `EMPTY_FILE` | `1` | Expected negative test (`edge_empty_pdf.pdf`). |

All `65` non-OCR processable documents (`40` digital PDFs + `15` spreadsheets + `10` non-OCR edge cases, totaling `67` ground-truth invoices across `75` pages) succeeded end-to-end (`100.00%` on non-OCR inputs).

---

## 3. Structured Extraction Metrics (`67` Evaluated Invoices)

Evaluated under `RulesFallbackExtractor` (keyless deterministic baseline; `GEMINI_API_KEY` not set).

- **Overall Header Exact Match Accuracy**: `0.8507` (`85.07%`)
- **Overall Header Numeric-Tolerance (`±0.01`) Accuracy**: `0.8507` (`85.07%`)
- **Overall Header Micro Precision / Recall / F1**: `0.8862` / `0.8489` / `0.8671` (`TP=444`, `FP=57`, `FN=79`)
- **Line-Item Precision / Recall / F1**: `1.0000` / `0.8841` / `0.9385` (`TP=122`, `FP=0`, `FN=16`)

### Per-Field Accuracy, Precision, Recall & F1

| Field | Support | Exact Acc | Tol Acc (`±0.01`) | Precision | Recall | F1 | TP / FP / FN |
|---|---|---|---|---|---|---|---|
| `invoice_number` | `67` | `0.2687` | `0.2687` | `0.2687` | `0.2727` | `0.2707` | `18 / 49 / 48` |
| `invoice_date` | `67` | `1.0000` | `1.0000` | `1.0000` | `1.0000` | `1.0000` | `67 / 0 / 0` |
| `supplier_name` | `67` | `1.0000` | `1.0000` | `1.0000` | `1.0000` | `1.0000` | `67 / 0 / 0` |
| `customer_name` | `67` | `1.0000` | `1.0000` | `1.0000` | `1.0000` | `1.0000` | `67 / 0 / 0` |
| `subtotal` | `67` | `0.8806` | `0.8806` | `1.0000` | `0.8788` | `0.9355` | `58 / 0 / 8` |
| `tax` | `67` | `0.9104` | `0.9104` | `1.0000` | `0.8966` | `0.9455` | `52 / 0 / 6` |
| `total` | `67` | `0.7612` | `0.7612` | `0.8621` | `0.7576` | `0.8065` | `50 / 8 / 16` |
| `currency` | `67` | `0.9851` | `0.9851` | `1.0000` | `0.9848` | `0.9923` | `65 / 0 / 1` |

---

## 4. Validation, Duplicate & Cross-Document Detection

| Metric | Measured Value | Notes |
|---|---|---|
| Injected Error Codes Detected | `7 / 10` (`0.7000`) | Expected codes across `9` injected error documents |
| Injected Error Docs Fully Matched | `6 / 9` (`0.6667`) | — |
| Clean Docs with False-Positive Errors | `16 / 56` (`28.57%`) | Caused by upstream `RulesFallbackExtractor` misses on `modern_pipe` and `multipage_two_page` (see Known Weaknesses) |
| Duplicates Caught | `1 / 1` (`1.0000`) | `edge_duplicate` matched `digital_pdf_001` (`DUPLICATE_INVOICE`) |
| Cross-Doc Mismatches Caught | `0 / 1` (`0.0000`) | `edge_cross_src_pdf` vs `edge_cross_tgt_csv` failed to join because `edge_cross_src_pdf` extracted `invoice_number="OICE"` instead of `INV-2026-...` |

---

## 5. Processing Latency (`65` Docs / `75` Pages)

| Scope | p50 (ms) | p95 (ms) |
|---|---|---|
| Per Document (End-to-End) | `52.474` | `89.665` |
| Per Page (End-to-End) | `47.705` | `87.735` |
| Stage: `ingest` | `12.962` | `23.283` |
| Stage: `extract` (`RulesFallbackExtractor`) | `1.857` | `2.649` |
| Stage: `validate` | `0.200` | `0.446` |
| Stage: `index` (`chunk_pages` + `all-MiniLM-L6-v2`) | `38.675` | `62.429` |

---

## 6. OCR Word Accuracy on Degraded Images & Scanned PDFs

| Metric | Measured Value |
|---|---|
| `tesseract_available` | `false` |
| `ocr_word_accuracy` | `null` (not measured locally) |
| `ocr_wer` | `null` (not measured locally) |
| Reason | `Tesseract OCR binary not found on PATH in local environment.` |

To measure real Tesseract OCR word accuracy inside the Docker image (where `tesseract-ocr` and `tesseract-ocr-eng` are installed), run:

```bash
docker compose run --rm api python -m eval.scripts.run_eval
```

---

## 7. Known Weaknesses Observed in This Run

The evaluation run exposed three concrete defects in `backend/app/extraction/fallback.py` (`RulesFallbackExtractor`), which have been logged in [`docs/HANDOFFS.md`](HANDOFFS.md) for A3 without modifying production code:

1. **`_INV_NUM_RE` header false match (`invoice_number` accuracy `26.87%`, `cross_doc` `0/1`)**:
   - `_INV_NUM_RE` matches the `INV` prefix inside standalone `"INVOICE"`, `"TAX INVOICE"`, and `"COMMERCIAL INVOICE"` title lines and captures `"OICE"` as the `invoice_number`.
   - Cascade impact: on `multipage_two_page` PDFs (`8` docs), page 1 extracts `"OICE"` while page 2 (`"INVOICE #INV-2026-XXXX - Page 2"`) extracts the real invoice number, causing `_split_pages_by_invoice` to split a single 2-page invoice into two separate invoices (leaving `subtotal`, `tax`, and `total` as `null` on invoice 0 and triggering false-positive `MISSING_FIELD` errors). It also prevented `edge_cross_src_pdf` from matching `edge_cross_tgt_csv` on `invoice_number`.
2. **`_TOTAL_RE` matches hyphenated `"Sub-Total:"` (`total` accuracy `76.12%`)**:
   - `_TOTAL_RE`'s negative lookbehind checks `(?<!sub)(?<!sub\s)(?<!line\s)` but omits `Sub-Total` with a hyphen. On all `8` `modern_pipe` invoices that label `"Sub-Total:"` before `"Grand Total:"`, `_TOTAL_RE` captured the subtotal value into `total`, triggering false-positive `TOTAL_MISMATCH` errors on clean documents.
3. **`_KNOWN_CURRENCIES` filtering masks `INVALID_CURRENCY` (`edge_invalid_currency`)**:
   - When an explicit `"Currency: ZZZ"` label appears, `RulesFallbackExtractor` discards `"ZZZ"` because it is not in `_KNOWN_CURRENCIES`, setting `currency=None` (`MISSING_FIELD` instead of Rule 4 `INVALID_CURRENCY`).
4. **Local environment gaps**:
   - `tesseract` binary is not installed on the Windows host, so all `40` OCR documents (`scanned_pdf` + `images`) failed with `OCR_ENGINE_UNAVAILABLE` and OCR word accuracy is `null` locally.
   - `GEMINI_API_KEY` was unset, so evaluation reflects `RulesFallbackExtractor` rather than `GeminiExtractor`.

---

## 8. Reproducing Evaluation

```bash
# 1. Regenerate the deterministic 107-document synthetic dataset
python -m eval.scripts.generate_dataset

# 2. Run the full evaluation suite locally
python -m eval.scripts.run_eval

# 3. Or run inside the Docker API image (includes Tesseract OCR)
docker compose run --rm api python -m eval.scripts.run_eval
```
