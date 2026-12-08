# Roles and ownership (never let two agents own the same directory)

| Agent | Owns | Must not touch |
|---|---|---|
| A0 Architect | docs/ARCHITECTURE.md, docs/SCHEMA.md, docs/API.md, docs/DECISIONS.md, Pydantic schemas in backend/app/core/schemas | feature code |
| A1 Platform | docker-compose, backend/app/{api,core,db,services}, migrations, queue wiring, auth, security middleware | pipeline, extraction, frontend |
| A2 Ingestion | backend/app/pipeline | api, db models (request changes via HANDOFFS) |
| A3 Intelligence | backend/app/{extraction,validation,search} | pipeline, api routes |
| A4 Frontend | frontend/ | backend |
| A5 QA/Eval | backend/tests, frontend e2e tests, eval/ | production code (report bugs via HANDOFFS) |
| A6 Docs | README.md, docs/EVALUATION.md, docs/AI_DISCLOSURE.md, docs/PROMPTS.md, walkthrough script | code |

Handoff format in docs/HANDOFFS.md: `[from -> to] [date] request, reason, acceptance check`.
