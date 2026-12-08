# Project: DocIntel, AI-Powered Document Intelligence System

## Purpose
Accept business documents (PDF, JPG, PNG, TIFF, XLSX, XLS, CSV), extract text (digital PDF text, OCR for scans and images, pandas for spreadsheets), extract structured invoice data as JSON with an LLM, validate it, flag records for manual review, and expose everything through a REST API and a web UI with keyword and semantic search.

This is a hiring assessment. Priorities, in order:
1. It runs end to end from a clean clone with `docker compose up`.
2. Every claim in the README and report is backed by something measured.
3. Code is simple, readable, tested and secure.
4. Visual polish comes last.

## Stack (fixed, do not change without asking)
- Backend: Python 3.11, FastAPI, SQLAlchemy 2 + Alembic, Pydantic v2
- Queue: Redis + Celery (or arq). One worker image.
- DB: PostgreSQL 16 + pgvector (relational, full-text and vector search in one DB)
- PDF text: PyMuPDF. OCR: Tesseract via pytesseract, OpenCV preprocessing. Tables: pdfplumber only if needed.
- Spreadsheets: pandas, openpyxl (xlsx), xlrd (xls), csv with encoding and delimiter sniffing
- LLM: provider interface with a Gemini implementation (API key from env) and a deterministic rules-based fallback extractor, so tests and demos work without a key
- Embeddings: local sentence-transformers (default) behind an interface
- Frontend: Next.js (App Router) + TypeScript + Tailwind + TanStack Query
- Tests: pytest, httpx, Playwright for one e2e flow
- Infra: docker-compose (api, worker, db, redis, web)

## Repo layout
backend/app/{api,core,db,pipeline,extraction,validation,search,services}
backend/tests/
frontend/
eval/{dataset,scripts,reports}
docs/{ARCHITECTURE.md,SCHEMA.md,API.md,EVALUATION.md,AI_DISCLOSURE.md,PROMPTS.md}
.agents/{rules,workflows}

## Commands
- Up: `docker compose up --build`
- Backend tests: `docker compose run --rm api pytest -q`
- Lint: `ruff check . && ruff format --check .` and `npm run lint && npm run typecheck`
- Eval: `docker compose run --rm api python -m eval.scripts.run_eval`

## Non-negotiables
- Contract first: `docs/API.md` and the Pydantic schemas are the source of truth. Change the contract before changing code.
- Never invent values. Missing or uncertain fields are `null` with a reason.
- Money is `Decimal`, never float. Amounts are serialized as strings.
- Every pipeline step writes a processing event.
- No secrets in the repo. Config comes from env vars; commit only `.env.example`.
- Read the relevant file in `.agents/rules/` before touching that area.
