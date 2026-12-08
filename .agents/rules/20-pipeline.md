# Ingestion pipeline rules

Flow: detect type -> route -> extract text/tables per page -> normalize -> store pages -> hand to extraction.

- PDF: use PyMuPDF text per page. If a page has fewer than ~20 meaningful characters or mostly images, rasterize at 300 DPI and OCR it. A document may mix digital and scanned pages; decide per page and record `method` (`text` or `ocr`) per page.
- Images (JPG, PNG, TIFF): TIFF may be multi-page; iterate all frames. Preprocess: grayscale, auto-rotate (use OSD), deskew, denoise, adaptive threshold. Record mean OCR confidence per page. If confidence is below a configurable threshold, mark the page `low_quality` (do not drop it).
- Spreadsheets: read every sheet. Detect the header row (first row with mostly non-empty string cells). Drop fully empty rows and columns. Keep sheet name, row index and original cell values for traceability. CSV: sniff encoding (utf-8, utf-8-sig, latin-1 fallback) and delimiter. xls via xlrd.
- Corrupted or password-protected files: catch the specific exception, set `failed` with a precise `error_code` (`CORRUPT_FILE`, `ENCRYPTED_FILE`, `UNSUPPORTED_TYPE`, `EMPTY_FILE`, `OCR_TIMEOUT`). Never crash the worker.
- Output of the pipeline is a `ParsedDocument` object (pages, tables, method, confidence, warnings). Extraction never reads raw files.
- Every step has a time budget and records its duration in `processing_events`.
