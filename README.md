# BillShield

A hospital bill auditor **proof of concept**: it checks an itemised hospital bill
against a rate schedule (PMJAY/CGHS/private) and a policy's clauses, flags likely
overcharges or non-payable items with a citation and a confidence score, routes every
flagged finding through a human reviewer, and drafts (never sends) a dispute letter
from the findings a reviewer approved.

**All data in this repository — bills, patients, policies, accounts — is synthetic.**
No real patient data is ever committed, processed, or sent anywhere by this project.
See [`docs/POLICY.md`](docs/POLICY.md) for the binding safety, PHI and money rules, and
[`docs/SPEC.md`](docs/SPEC.md) for the full specification and requirement IDs (`FR-*`,
`SEC-*`, `AI-*`, `NFR-*`) referenced throughout the code, tests and this document.

## What it does

1. **Upload** a bill (structured JSON or a text PDF) and pick a policy/scheme.
2. **Extract** structured line items; a deterministic gate checks the arithmetic
   before anything else runs.
3. **Match** each line against a rate table (exact code match) and, for anything
   unmatched, the policy's clauses (BM25 search over the policy text).
4. **Flag** likely overcharges and non-payable items — every amount is computed by
   plain Python (`app/rules.py`), never by a model; an LLM only narrates *why* a
   deterministic finding was raised, in plain English, and never sets its own
   confidence.
5. **Approve** — a human reviewer approves or rejects every finding in the browser
   (`web/`, the primary UI) or the Streamlit fallback UI. The person who uploaded a
   case can never review its own findings (the "four-eyes rule").
6. **Draft a letter** from the approved findings. BillShield never sends it — a human
   reads it, edits it if needed, and sends it themselves.

## Setup

### Backend (Python)

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate      macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
```

Then edit `.env` and fill in, at minimum:

- `SESSION_SECRET` — any long random string, used to sign session cookies and CSRF
  tokens (`SEC-16`, `SEC-17`). Generate one yourself, e.g. `python -c "import secrets;
  print(secrets.token_hex(32))"`.
- `SEED_PASSWORD_REVIEWER_1`, `SEED_PASSWORD_REVIEWER_2`, `SEED_PASSWORD_UPLOADER_1` —
  passwords (12+ characters) for three synthetic demo accounts.
- For local development against the web frontend, set `SESSION_COOKIE_SECURE=false`
  (the default is `true`, meant for a real HTTPS deployment).

**`.env` is never committed** — it's already gitignored, and only `.env.example`
(placeholder values) is tracked (`SEC-08`).

Seed the demo accounts and the sample rate tables/policies:

```bash
python scripts/seed_reviewers.py
python scripts/seed_samples.py
```

Run the API:

```bash
python -m uvicorn app.main:app --reload
```

Run the backend tests (offline, fake LLM only — `NFR-02`):

```bash
python -m pytest -q
```

### Web frontend (React, `web/`) — the primary UI

A browser UI covering login, uploading a bill, running/retrying analysis, correcting a
bill line, the review queue, case detail, approving/rejecting a finding, and the draft
letter view (`FR-35`–`FR-40`).

```bash
cd web
npm install
npm run dev
```

This expects the API running on `http://localhost:8000` (see above), with
`SESSION_COOKIE_SECURE=false` in `.env` so the session cookie works over plain
`http://localhost`. The dev server proxies `/api/*` to the backend same-origin, so the
browser only ever holds the httpOnly session cookie — never an API key.

```bash
npm test                              # Vitest + React Testing Library + MSW
npm run build                         # type-check + production build
npx playwright install chromium       # one-time browser download
npm run e2e                           # Playwright end-to-end test (NFR-08)
```

The Playwright test runs against its own throwaway backend and database — see
[`web/README.md`](web/README.md) for details; it never touches your `billshield.db`
or `.env`.

### Streamlit fallback UI

```bash
streamlit run ui/app.py
```

The original demo UI (talks to the API over HTTP, on its own). It stays as a fallback
now that `web/` covers the same upload → analyse → review → letter flow (`FR-30`); it
receives no new features.

## Architecture, in brief

See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for the full module map, sequence
diagrams and state machines. In short:

- **`app/rules.py`** computes every amount, confidence label and total. It never calls
  the LLM.
- **`app/llm.py`** is the single entry point for any model call — it masks PHI before
  sending anything, wraps bill/policy text in `<bill_data>`/`<policy_text>` tags marked
  as data (never instructions), and enforces a strict JSON schema on the reply.
- **`app/agent.py`** narrates the findings `rules.py` already computed, using exactly 6
  read-and-propose tools, capped at 8 steps, ending only via `submit_findings`. It
  cannot approve, reject, or write an amount.
- **`app/masking.py`** replaces patient-identifying values with tokens (`[PATIENT]`,
  `[UHID]`, …) before anything reaches the LLM or a rejection-reason memory store.
- **`web/`** and **`ui/app.py`** are two separate frontends over the same read/write
  HTTP API; neither computes an amount — they only format what the API already
  returned.
- **`mcp_server.py`** is a separate, read-only server (4 tools, no write verbs) for a
  reviewer's own AI client to inspect flagged cases via `/mcp`.

## What the key requirement IDs mean

A few of the security/process rules that show up throughout the code, in plain terms:

| ID | In plain terms |
|---|---|
| `FR-17` | A reviewer approves or rejects each finding, and may edit only its explanation text — never an amount. |
| `FR-19` | The dispute letter is a draft only; BillShield never sends it. |
| `FR-32`–`FR-34` | Reviewers sign in with a username/password; a signed cookie tracks who's logged in. |
| `SEC-09` | The stored letter keeps `[PATIENT]`-style tokens; only the on-screen/download view fills in real details. |
| `SEC-12`–`SEC-17` | Only a real reviewer session — never an API key — can approve or reject a finding, and every such request needs a matching CSRF token. |
| `SEC-21` | Uploading a case, correcting a line, running analysis, and generating a letter all require a real reviewer session too — an API key can no longer fake any of these. |
| `SEC-22` | The web frontend never renders raw HTML from bill/policy/citation text, and never writes a security token to browser storage. |
| `FR-35`–`FR-37` | What the browser UI (`web/`) can do: sign in, see the review queue and a case's findings, approve/reject a finding, and view/generate the draft letter. |
| `FR-38`–`FR-40` | The browser UI can also upload a bill, run/retry analysis, and correct a bill line — the same flows Streamlit has always had. |
| `NFR-08` | One automated browser test drives upload, analysis, the approve/reject and letter flow, and a mid-session re-login as a different user, against its own disposable test backend — never real data. |

See [`docs/SPEC.md`](docs/SPEC.md) §2–§12 for the authoritative definitions, and
[`docs/POLICY.md`](docs/POLICY.md) for the rules these requirements exist to enforce.

## Screenshots

_(placeholder — add screenshots of the review queue, case detail with findings, and
the draft letter view here)_

## Project layout

```
app/            FastAPI backend: routes, rules, extraction, masking, RAG, the agent, letters
mcp_server.py   Read-only MCP server (stdio) for an external AI client
ui/             Streamlit fallback UI
web/            React frontend (primary UI): login, upload, analyse, line correction,
                cases, case detail, review actions, letter view
scripts/        Data loading and account-seeding utilities
samples/        Synthetic bills, reference rate tables/policies, and attack samples
evals/          Real-LLM golden-set evaluation runner
tests/          Backend pytest suite (fake LLM, offline)
docs/           SPEC, POLICY, ARCHITECTURE, BRIEF, DECISIONS, EVALS
```
