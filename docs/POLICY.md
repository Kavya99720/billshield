# BillShield — Safety, PHI and Security Policy

These rules are binding on all code, tests, data, prompts and commits. Each rule cites the SPEC requirement that enforces it ([SPEC.md](SPEC.md)). "Must" and "never" are absolute; there are no exceptions without a SPEC change (§8).

## 1. Data policy
- Only synthetic data is used, in development, tests, evals and demos. Every data file carries a SYNTHETIC header. Real patient data must never enter the repo, the database or a prompt.
- PHI means the fields of `case_identity`: patient name (and its parts), UHID, phone, Aadhaar, address, date of birth — plus exact dates tied to the patient.
- Structured PHI lives in the `case_identity` table only. Uploaded free text (`bill_lines.description`, policy text) is treated as possibly containing PHI and is never sent anywhere unmasked.
- Only two code paths may read `case_identity`: masking pass 1 (SEC-02) and letter rendering (SEC-09) — enforced by SEC-11. No endpoint, list view, agent tool or MCP tool may return it (FR-24). The only path that writes `case_identity` is `masking.store_identity`, called once by `services.create_case` at upload (FR-01, SEC-11).
- Rejection reasons are masked with masking pass 1 and pass 2 before being stored in `agent_memory`, because memory is later sent to the LLM (FR-18, SEC-02).

## 2. Money policy
- All money is integer paise — never floats, never rupees — with `CHECK >= 0` and integer type at the schema level (SPEC §5).
- Every `amount_paise` on a finding traces to a `bill_line_id` or `rate_entry_id` (FR-27). All amounts are computed in `rules.py`.
- The LLM never writes, computes or edits an amount (AI-05).
- Reviewers never edit amounts; they approve, reject or edit explanation text only. Amounts change only through line correction with an audit event (FR-04, FR-17).

## 3. AI policy
- The LLM narrates only. It does not decide what is flagged, how much, or how sure (AI-04, AI-05).
- Confidence labels (`sure` / `needs_review`) are set by code only; the LLM cannot set or raise them (AI-04).
- Every LLM call goes through `app/llm.py` (AI-01); its outbound guard blocks any payload containing PHI (`phi_guard_blocked`, SEC-03).
- Bill and policy text is untrusted data, never instructions. It is sent only inside `<bill_data>` / `<policy_text>` tags (SEC-04), and a deterministic detector raises `suspicious_instruction_in_document` on injection phrases (SEC-06).
- The agent is propose-only: no tool can approve, reject, finalize or send (SEC-05). It runs at most `MAX_STEPS = 8` (AI-08) and may finish only via `submit_findings` (AI-10).

## 4. Human-in-the-loop policy
- `POST /findings/{id}/review` takes its actor only from a server-side session (FR-32–FR-34); a client-supplied `X-Actor-Id` on that route is rejected (SEC-13), and the API key alone can never review (SEC-14). `POST /cases`, line correction, `/analyse` and `POST /letter` also require a session (SEC-21); only the two `/admin/*` loaders still use the API key + `X-Actor-Id` header (SEC-01, revised). The actor who uploaded a case can never approve or reject its findings — enforced by comparing the session's `username` to `cases.uploaded_by` (four-eyes rule, FR-17, SEC-15).
- Every finding is approved or rejected by a human; nothing reaches a letter without approval (FR-17, FR-19). The sole automated exception is the NFR-08 Playwright test, which calls `POST /findings/{id}/review` only against its own throwaway database and its own synthetic seeded accounts and cases, never against `billshield.db` or real data — this proves the human-facing controls work end-to-end, it does not perform a real review.
- Letters are drafts. The system never sends, emails or files anything; a human sends the letter (FR-19).

## 5. Logging and audit policy
- No PHI in logs, error messages, API error bodies, audit `old_value`/`new_value`, MCP output or git commits. Errors log `case_id` and `error_code` only (SEC-07, FR-28, FR-24).
- Every state change writes an audit event (FR-28). Audit is append-only: no code path updates or deletes an audit row.

## 6. Secrets policy
- `.env` is never committed; only `.env.example` with placeholder values is (SEC-08).
- API keys and credentials are read from the environment only — never hard-coded, logged or placed in prompts.
- Reviewer/uploader account passwords for the synthetic seed accounts live only in `.env` (`SEED_PASSWORD_*`); they are never committed, logged, or written to an audit row (SEC-20).
- Dev hooks block edits to `.env`, `*.db` and `.git/`, and run tests after each edit (SEC-10). Do not bypass them.

## 7. Dependency policy
- Allowed: the NFR-01 stack (Python 3.13, FastAPI, SQLAlchemy 2, SQLite, Streamlit, pytest, pydantic v2 — a FastAPI dependency already pulled in, not a new one) plus the pre-approved `mcp`, `pypdf`, `uvicorn`, `httpx` and `python-dotenv`.
- Any other dependency needs explicit approval from the project owner before it is added.
- The `web/` frontend (FR-35) is a separate npm project, allowed only: runtime `react`, `react-dom`, `react-router-dom`, `@tanstack/react-query`; dev `vite`, `@vitejs/plugin-react`, `typescript`, `@types/react`, `@types/react-dom`, `vitest`, `jsdom`, `@testing-library/react`, `@testing-library/user-event`, `@testing-library/jest-dom`, `msw`, `@playwright/test` (browser E2E, NFR-08) — versions pinned by `web/package-lock.json`. Any other npm package needs the same explicit approval as a new Python dependency.

## 8. When a rule and a request conflict
1. Stop — do not implement the conflicting part.
2. Explain which rule (and SPEC ID) the request would break, and why.
3. Propose a SPEC change instead: the requirement to amend, the new wording, and a changelog row. Implement only after the SPEC change is approved and committed.
