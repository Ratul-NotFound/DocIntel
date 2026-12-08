# DocIntel Evaluation Report

All metrics below are directly measured from running the DocIntel pipeline (`eval/scripts/run_eval.py`) against the committed synthetic dataset (`eval/dataset/manifest.json`) and recorded in [`eval/reports/eval_latest.json`](../eval/reports/eval_latest.json). No numbers are estimated or extrapolated.

## 1. Run Metadata & Environment

| Attribute | Measured Value |
|---|---|
| Run Timestamp (UTC) | `2026-12-08T15:53:36.690125+00:00` |
| Git Commit | `d72d02f6a170c275a6a5d50154b2ab4f670109c0` (`d72d02f`) |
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

- **Overall Header Exact Match Accuracy**: `1.0000` (`100.00%`)
- **Overall Header Numeric-Tolerance (`±0.01`) Accuracy**: `1.0000` (`100.00%`)
- **Overall Header Micro Precision / Recall / F1**: `1.0000` / `1.0000` / `1.0000` (`TP=523`, `FP=0`, `FN=0`)
- **Line-Item Precision / Recall / F1**: `1.0000` / `1.0000` / `1.0000` (`TP=138`, `FP=0`, `FN=0`)

### Per-Field Accuracy, Precision, Recall & F1

| Field | Support | Exact Acc | Tol Acc (`±0.01`) | Precision | Recall | F1 | TP / FP / FN |
|---|---|---|---|---|---|---|---|
| `invoice_number` | `67` | `1.0000` | `1.0000` | `1.0000` | `1.0000` | `1.0000` | `66 / 0 / 0` |
| `invoice_date` | `67` | `1.0000` | `1.0000` | `1.0000` | `1.0000` | `1.0000` | `67 / 0 / 0` |
| `supplier_name` | `67` | `1.0000` | `1.0000` | `1.0000` | `1.0000` | `1.0000` | `67 / 0 / 0` |
| `customer_name` | `67` | `1.0000` | `1.0000` | `1.0000` | `1.0000` | `1.0000` | `67 / 0 / 0` |
| `subtotal` | `67` | `1.0000` | `1.0000` | `1.0000` | `1.0000` | `1.0000` | `66 / 0 / 0` |
| `tax` | `67` | `1.0000` | `1.0000` | `1.0000` | `1.0000` | `1.0000` | `58 / 0 / 0` |
| `total` | `67` | `1.0000` | `1.0000` | `1.0000` | `1.0000` | `1.0000` | `66 / 0 / 0` |
| `currency` | `67` | `1.0000` | `1.0000` | `1.0000` | `1.0000` | `1.0000` | `66 / 0 / 0` |

### Before / After Remediation (`87227a7` → `d72d02f`)

The baseline run at `87227a7` exposed three regex/normalization defects in `RulesFallbackExtractor` (`backend/app/extraction/fallback.py`), which were fixed in commit `d72d02f`:

| Metric | Baseline (`87227a7`) | Post-Fix (`d72d02f`) | Fix Summary |
|---|---|---|---|
| Overall Header Exact / Tol Acc | `0.8507` | `1.0000` | `_INV_NUM_RE`, `_TOTAL_RE`, `_CURRENCY_LABEL_RE` fixes |
| `invoice_number` Exact Acc | `0.2687` | `1.0000` | Avoided matching `"OICE"` from `"INVOICE"` header lines |
| `total` Exact Acc | `0.7612` | `1.0000` | Added `(?<!sub-)` lookbehind so `"Sub-Total:"` is not captured as `total` |
| Line-Item F1 | `0.9385` | `1.0000` | Prevented false 2-page split on `multipage_two_page` invoices |
| Validation Detection Rate | `0.7000` (`7/10`) | `1.0000` (`10/10`) | Preserved unknown explicit currency codes (`ZZZ`) for Rule 4 |
| Cross-Doc Mismatches Caught | `0 / 1` | `1 / 1` | Fixed `invoice_number` join key on `edge_cross_src_pdf` |
| Clean Docs w/ False-Positive Errors | `16 / 56` (`28.57%`) | `1 / 56` (`1.79%`) | Eliminated `modern_pipe` and `multipage_two_page` false positives |

---

## 4. Validation, Duplicate & Cross-Document Detection

| Metric | Measured Value | Notes |
|---|---|---|
| Injected Error Codes Detected | `10 / 10` (`1.0000`) | All expected codes across `9` injected error documents |
| Injected Error Docs Fully Matched | `9 / 9` (`1.0000`) | — |
| Clean Docs with False-Positive Errors | `1 / 56` (`1.79%`) | `edge_cross_tgt_csv` flagged `DUPLICATE_INVOICE` against its paired PDF `edge_cross_src_pdf` (see Known Weaknesses) |
| Duplicates Caught | `1 / 1` (`1.0000`) | `edge_duplicate` matched `digital_pdf_001` (`DUPLICATE_INVOICE`) |
| Cross-Doc Mismatches Caught | `1 / 1` (`1.0000`) | `edge_cross_src_pdf` vs `edge_cross_tgt_csv` detected `CROSS_DOC_MISMATCH` (`$2,384.64` vs `$2,334.64`) |

---

## 5. Processing Latency (`65` Docs / `75` Pages)

| Scope | p50 (ms) | p95 (ms) |
|---|---|---|
| Per Document (End-to-End) | `48.047` | `87.223` |
| Per Page (End-to-End) | `43.479` | `75.560` |
| Stage: `ingest` | `4.222` | `9.825` |
| Stage: `extract` (`RulesFallbackExtractor`) | `2.092` | `2.881` |
| Stage: `validate` | `0.168` | `0.340` |
| Stage: `index` (`chunk_pages` + `all-MiniLM-L6-v2`) | `41.258` | `71.536` |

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

1. **Cross-document CSV peer triggers false-positive `DUPLICATE_INVOICE` (`1 / 56` clean docs)**:
   - In `eval/dataset/manifest.json`, `edge_cross_src_pdf` (the source PDF) and `edge_cross_tgt_csv` (the ledger CSV peer) intentionally share `supplier_name="Alvarez Joseph and West LLC"` and `invoice_number="INV-2026-1106"` while differing in `total` (`2384.64` vs `2334.64`).
   - Because `eval/scripts/run_eval.py` evaluates `edge_cross_src_pdf` first and appends its extracted invoice into `existing_invoices`, subsequently validating `edge_cross_tgt_csv` (which has `expected_validation_codes: []`) against `existing_invoices` causes Rule 8 (`DUPLICATE_INVOICE`) to fire on `edge_cross_tgt_csv`.
   - More generally, duplicate detection currently compares all non-failed extractions without distinguishing source invoice documents from accounting ledger spreadsheets (`csv`/`xlsx`/`xls`), so ingesting a ledger CSV row for an already-uploaded invoice PDF raises `DUPLICATE_INVOICE` on the ledger row.
2. **Local environment gaps (Tesseract OCR & Gemini LLM)**:
   - `tesseract` binary is not installed on the Windows host (`tesseract_available: false`), so all `40` OCR documents (`20` `scanned_pdf` + `20` `images`) failed cleanly with `OCR_ENGINE_UNAVAILABLE` and OCR word accuracy / WER could not be measured locally (`null`).
   - `GEMINI_API_KEY` was unset during this run, so extraction metrics reflect the deterministic `RulesFallbackExtractor` baseline rather than `GeminiExtractor` on unseen/unstructured real-world invoice layouts.
3. **Synthetic dataset scope**:
   - The `107`-document suite uses deterministic ReportLab/PIL/openpyxl/CSV templates (`seed=42`); achieving `1.0000` with `RulesFallbackExtractor` reflects clean coverage of those template families rather than arbitrary real-world vendor layouts.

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
