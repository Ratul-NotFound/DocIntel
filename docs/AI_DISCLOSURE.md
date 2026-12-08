# AI Disclosure & Verification Statement

This document provides a transparent disclosure of how AI tools were used during **engineering development** and at **runtime** inside **DocIntel**, along with the human and automated verification steps executed against the codebase.

---

## 1. AI Assistance Used During Development

- **Tooling:** Google Antigravity multi-agent coding environment powered by Gemini models.
- **Role in Engineering Workflow:**
  - **Phase P0 (Architecture & Contracts):** Drafted `docs/ARCHITECTURE.md`, `docs/SCHEMA.md`, `docs/API.md`, `docs/DECISIONS.md`, and the contract-first Pydantic v2 schemas (`backend/app/core/schemas/`).
  - **Phases P1–P4 (Platform, Ingestion, Intelligence, Frontend):** Scaffolded and implemented the 5-container `docker-compose.yml`, SQLAlchemy 2 + Alembic migrations, PyMuPDF/OpenCV/Tesseract/spreadsheet ingestion pipeline, `GeminiExtractor` + `RulesFallbackExtractor` + 10-rule `Decimal` validation + `pgvector` hybrid search, and the Next.js App Router UI with `openapi-typescript` generated types.
  - **Phases P5–P6 (QA, Evaluation & Docs):** Authored the `pytest` unit/integration suite, Playwright E2E flow (`frontend/tests/e2e/flow.spec.ts`), deterministic `107`-document synthetic dataset generator & evaluation runner (`eval/scripts/`), and project documentation.
- **Human Oversight & Ownership:** All architectural decisions, stack constraints, non-negotiables (`AGENTS.md`), and acceptance gates were defined and reviewed under strict file-ownership rules (`.agents/rules/`), with bug-fix handoffs (`docs/HANDOFFS.md`) resolved from measured evaluation findings before final sign-off.

---

## 2. Runtime AI & ML Components

DocIntel uses AI/ML models strictly inside well-defined interfaces with deterministic guardrails:

1. **Structured Invoice Extraction (`backend/app/extraction/`)**:
   - **LLM Provider (`GeminiExtractor`):** Calls `gemini-2.5-flash` via `google-genai` when `GEMINI_API_KEY` is configured, using structured JSON mode (`response_schema`), `temperature=0.0`, versioned prompts (`invoice_v1`), and SHA-256 `llm_cache`.
   - **Deterministic Fallback (`RulesFallbackExtractor`):** Runs automatically when `GEMINI_API_KEY` is empty/unset, allowing offline testing, CI, and keyless evaluation.
   - **Anti-Hallucination & Code-Only Math:** Prompts forbid guessing or computing numbers. Every extracted value requires a `{ "page", "snippet" }` citation verified by fuzzy string matching (`rapidfuzz`) against extracted page text; unverified values are forced to `null` with `status: "uncertain"`. All arithmetic validation runs exclusively in Python with `Decimal`.
2. **Semantic Embeddings (`backend/app/search/`)**:
   - Uses local `sentence-transformers/all-MiniLM-L6-v2` (384-dimensional unit vectors) stored in PostgreSQL `pgvector` with an HNSW cosine index (`vector_cosine_ops`) and combined with PostgreSQL FTS via Reciprocal Rank Fusion (RRF). Includes `HashFallbackEmbeddingProvider` for fast unit/integration testing.

---

## 3. Verification Performed

All claims in `README.md` and `docs/EVALUATION.md` correspond to executed commands and committed artifacts:

| Check | Command | Measured Outcome |
|---|---|---|
| Backend Unit & Integration Suite | `pytest -q` (in `backend/`) | `62 passed in 10.22s` (exit `0`) |
| Backend Formatting | `ruff format --check .` (in `backend/`) | `78 files already formatted` (exit `0`) |
| Backend Lint | `ruff check .` (in `backend/`) | `1` import-order issue (`I001`) reported in `backend/tests/integration/test_integration_suite.py`; `0` issues in `backend/app/` |
| Frontend ESLint | `npm run lint` (in `frontend/`) | `No ESLint warnings or errors` (exit `0`) |
| Frontend TypeScript Check | `npm run typecheck` (in `frontend/`) | `tsc --noEmit` passed with `0` errors (exit `0`) |
| Playwright E2E Lifecycle Test | `npx playwright test` (against `eval/scripts/e2e_backend.py` + Next.js) | `1 passed` covering upload -> review queue -> split view -> correction -> history -> approve -> keyword/semantic/hybrid search -> zero console/HTTP errors |
| 107-Doc Synthetic Evaluation | `python -m eval.scripts.run_eval` | Recorded in `eval/reports/eval_latest.json` (`65/105` non-OCR succeeded, `1.0000` header & line-item accuracy/F1 on `67` invoices, `10/10` validation detection, `40` OCR docs returned `OCR_ENGINE_UNAVAILABLE` because `tesseract` binary is absent on local Windows host) |
| Compose & Secret Hygiene | `docker compose config --quiet` & `git ls-files .env` | Validated Compose config (`exit 0`); zero `.env` or API keys tracked in git |

> [!NOTE]
> Full multi-container `docker compose up --build` runtime execution was not run on the local Windows evaluation host because Docker Desktop requires WSL2/Hyper-V enabled; container-specific OCR accuracy (`tesseract-ocr`) should be measured inside the Linux Docker `api` image via `docker compose run --rm api python -m eval.scripts.run_eval`.
