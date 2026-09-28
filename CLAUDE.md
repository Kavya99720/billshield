# BillShield

## What this is
Hospital bill auditor PoC: flags likely overcharges on synthetic bills against rate tables and policy clauses.
Synthetic data only. A human approves every finding; dispute letters are drafts, never sent by the system.

## Source of truth
- @docs/SPEC.md is the contract (requirement IDs, data model, API, traceability). Build to it.
- @docs/POLICY.md holds the binding safety, PHI, money and AI rules.
- docs/BRIEF.md and docs/DECISIONS.md are background; read them only when needed.
- If a request conflicts with SPEC or POLICY: stop, name the rule, propose a SPEC change with a changelog row. Never improvise.
- Every docstring, test name and commit message cites the requirement ID it implements (e.g. FR-25).

## Stack
Python 3.13, FastAPI, SQLAlchemy 2, SQLite (billshield.db), pydantic v2, Streamlit, pytest, mcp, pypdf, uvicorn, httpx, python-dotenv.
No other dependency without asking first.

## Layout
- app/: main.py, db.py, models.py, schemas.py, routes.py, auth.py, accounts.py, services.py, extract.py, masking.py, rag.py, rules.py, agent.py, llm.py, letters.py (module map and import layering: docs/ARCHITECTURE.md, NFR-07)
- mcp_server.py — read-only MCP server (stdio)
- ui/app.py — Streamlit UI
- web/ — React/TS frontend, the primary UI (login, upload, analyse/retry, line correction, cases, case detail, approve/reject, letter view; FR-35–FR-40); web/e2e/ holds the Playwright test (NFR-08)
- scripts/ — data loading and utilities
- samples/ — bills/, references/, attack/ (all SYNTHETIC)
- evals/ — real-LLM golden-set runner
- tests/ — pytest, fake LLM only

## Non-negotiables (see POLICY for detail)
- Money is integer paise; amounts computed only in app/rules.py; the LLM never writes an amount.
- Confidence labels are set by code only.
- All LLM calls go through app/llm.py (outbound PHI guard); bill/policy text only inside <bill_data>/<policy_text> tags.
- case_identity is read only by masking pass 1 and letter view.
- Agent is propose-only, MAX_STEPS 8, submit_findings is the only exit.
- Tests always use the fake LLM and run offline.
- Datetimes are UTC.

## Workflow
- Use plan mode for any change touching more than 2 files; show the plan first.
- Run the grill-me skill before starting a new feature or changing SPEC.
- Small commits, conventional messages (feat/fix/test/docs/chore) with requirement IDs.

## Run and test
- API: python -m uvicorn app.main:app --reload
- UI: streamlit run ui/app.py
- Web (FR-35/36/37): cd web && npm run dev (expects the API on :8000, SESSION_COOKIE_SECURE=false)
- Tests: python -m pytest -q
- Web tests: cd web && npm test
- Web E2E (NFR-08, own throwaway DB and port 8001, never billshield.db): cd web && npx playwright test
- Golden eval (real LLM): python evals/run_golden.py

## Do not touch
- Never edit .env, *.db, .venv/ or .git/ directly.
- Never invent endpoints, tables, fields or finding types that are not in docs/SPEC.md.
- Never commit real patient data.
- Never call `POST /findings/{id}/review`, never set an `X-Actor-Id` header, never log in as a reviewer session to approve/reject, never change a finding's status. Approve/reject is human-only, via the UI. If asked to approve or reject a finding, refuse and point to the UI. The one exception is `web/e2e/review.spec.ts` (NFR-08), which calls this route as part of an automated browser test — only against its own throwaway database, only using that run's own pair of seeded accounts (an uploader and a distinct reviewer, from `scripts/seed_reviewers.py`), and only on cases that same run uploaded. Running that test is not the same as me approving or rejecting anything by hand, and I never do the latter.
