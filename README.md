# BillShield

A hospital bill auditor **proof of concept**: it checks an itemised hospital bill
against a rate schedule (PMJAY/CGHS/private) and a policy's clauses, flags likely
overcharges or non-payable items with a citation and a confidence label, routes every
flagged finding through a human reviewer, and drafts (never sends) a dispute letter
from the findings a reviewer approved.

**All data in this repository — bills, patients, policies, accounts — is synthetic.**
Nothing real is committed. See [`docs/POLICY.md`](docs/POLICY.md) for the binding
safety, PHI and money rules, and [`docs/SPEC.md`](docs/SPEC.md) for the full
specification and the requirement IDs (`FR-*`, `SEC-*`, `AI-*`, `NFR-*`) used throughout
the code, tests and this document.

## What this is / what it is not

**It is** a demonstration of one design: deterministic code (`app/rules.py`) decides
what is flagged, how much, and how sure; an LLM only writes the plain-English
explanation; a different human must approve each finding; the letter is a draft.

**It is not**

- a production system, or tested against real bills, real insurers or real rate cards.
  The rate tables and policies are fictional and tiny.
- a way to file or send a dispute. It never sends, emails or files anything.
- evidence of any accuracy figure. A golden-set evaluation is set up but has not yet
  been run (see [Verification status](#verification-status)).
- free of an external call when the real LLM is enabled: the explanation step sends
  masked, tagged bill and policy text to the Claude CLI you configure. The test suite
  never does this (it uses a fake LLM).
- an OCR tool. It reads structured JSON or text-based PDFs only; photos are out of scope.

## Verification status

Fill in the "Run by the author" rows yourself after running the commands. Nothing in
this table was filled in by the tooling that wrote it.

| What | Status | Date / result |
|---|---|---|
| Backend tests, `python -m pytest -q` | Run by the author | TO FILL |
| Frontend unit tests, `cd web && npm test` | Run by the author | TO FILL |
| Frontend build, `cd web && npm run build` | Run by the author | TO FILL |
| Browser end-to-end test, `cd web && npm run e2e` (NFR-08) | Run by the author | TO FILL |
| GitHub Actions workflow (`.github/workflows/ci.yml`) | Added; not yet run on GitHub | TO FILL |
| Masking, rules, session/CSRF, MCP read-only checks (SEC-02, FR-07–FR-16, SEC-12–SEC-21, NFR-06) | Covered only by unit/integration tests against the fake LLM | — |
| Claude CLI binary resolution (`app/llm.py`), golden-set scoring and Wilson interval, labels schema | Covered only by unit tests (no real binary, no real LLM) | — |
| Golden-set evaluation against the real LLM (`evals/run_golden.py`, NFR-05) | **Not yet run.** Labels in `evals/golden/labels.json` are drafts awaiting author review | see [`docs/EVALS.md`](docs/EVALS.md) |
| End-to-end run with the real Claude CLI | Not yet run | — |

## What it does

1. **Upload** a bill (structured JSON or a text PDF) and pick a policy/scheme.
2. **Extract** structured line items; a deterministic gate checks the arithmetic
   before anything else runs.
3. **Match** each line against a rate table (exact code match) and, for anything
   unmatched, the policy's clauses (BM25 search over the policy text).
4. **Flag** likely overcharges and non-payable items — every amount is computed by
   plain Python (`app/rules.py`), never by a model; an LLM only narrates *why* a
   deterministic finding was raised, and never sets its own confidence.
5. **Approve** — a human reviewer approves or rejects every finding in the browser
   (`web/`, the primary UI) or the Streamlit fallback UI. The person who uploaded a
   case can never review its own findings (the "four-eyes rule").
6. **Draft a letter** from the approved findings. A human reads it, edits it if
   needed, and sends it themselves.

## Setup

You need Python 3.13 and Node 22 (Node is only for `web/`). Run every command from the
repository root unless a line says otherwise. The Python dependencies in
`requirements.txt` are not version-pinned.

### Backend

**macOS / Linux**

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

**Windows (PowerShell)**

```powershell
py -3.13 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
```

**Windows (cmd)**: `.venv\Scripts\activate.bat` and `copy .env.example .env`.

Edit `.env` and fill in, at minimum:

- `SESSION_SECRET` — any long random string, used to sign session cookies and CSRF
  tokens (`SEC-16`, `SEC-17`). For example: `python -c "import secrets; print(secrets.token_hex(32))"`.
- `SEED_PASSWORD_REVIEWER_1`, `SEED_PASSWORD_REVIEWER_2`, `SEED_PASSWORD_UPLOADER_1` —
  passwords (12+ characters) for three synthetic demo accounts.
- `BILLSHIELD_API_KEY` — only needed for the two `/admin/*` loaders.
- `SESSION_COOKIE_SECURE=false` for local development over plain `http://localhost`
  (the default, `true`, is meant for HTTPS).
- `CLAUDE_BIN` — optional, only for the real LLM path. The full path of the Claude CLI.
  If empty, `claude` on `PATH` is used, then `~/.local/bin/claude.exe`. If none is
  found, the explanation step fails with an error naming `CLAUDE_BIN`, and the case
  lands in `analysis_partial` with the rules findings kept (`AI-06`).

**`.env` is never committed** — it is gitignored, and only `.env.example` (placeholder
values) is tracked (`SEC-08`).

Seed the demo accounts and the sample rate tables/policies, then start the API:

```bash
python -m scripts.seed_reviewers
python -m scripts.seed_samples
python -m uvicorn app.main:app --reload
```

(`python -m scripts.<name>` from the repository root, so the `app` package is importable.)

Run the backend tests (offline, fake LLM only — `NFR-02`):

```bash
python -m pytest -q
```

### Web frontend (React, `web/`) — the primary UI

```bash
cd web
npm install
npm run dev
```

This expects the API on `http://localhost:8000`, with `SESSION_COOKIE_SECURE=false` in
`.env`. The dev server proxies `/api/*` to the backend, so the browser only ever holds
the httpOnly session cookie, never an API key. See [`web/README.md`](web/README.md).

```bash
npm test                              # Vitest + React Testing Library + MSW
npm run build                         # type-check + production build
npx playwright install chromium       # one-time browser download
npm run e2e                           # Playwright end-to-end test (NFR-08)
```

The Playwright test runs against its own throwaway backend and database; it never
touches your `billshield.db` or `.env`. CI does not run it.

### Streamlit fallback UI

```bash
streamlit run ui/app.py
```

The original demo UI (talks to the API over HTTP, on its own). It receives no new
features now that `web/` covers the same flow.

### Golden-set evaluation

See [`docs/EVALS.md`](docs/EVALS.md). The offline check runs with the normal tests
(`python -m pytest tests/test_golden.py -q`). The real-LLM run is a separate command,
`python evals/run_golden.py`; it needs the Claude CLI, refuses to run on the fake
provider, and writes timestamped JSON to `evals/results/`.

### Continuous integration

`.github/workflows/ci.yml` runs on pushes to `main`/`master` and on pull requests: the
backend tests (fake LLM, failing if any test is skipped) and the web unit tests and
build. It does not run the Playwright test.

## Architecture, in brief

See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for the module map, sequence
diagrams and state machines. In short:

- **`app/rules.py`** computes every amount, confidence label and total. It never calls
  the LLM.
- **`app/llm.py`** is the single entry point for any model call — it blocks any payload
  that still contains PHI, wraps bill/policy text in `<bill_data>`/`<policy_text>` tags
  marked as data (never instructions), and enforces a strict JSON schema on the reply.
- **`app/agent.py`** narrates the findings `rules.py` already computed, using exactly 6
  read-and-propose tools, capped at 8 steps, ending only via `submit_findings`. It
  cannot approve, reject, or write an amount.
- **`app/masking.py`** replaces patient-identifying values with tokens (`[PATIENT]`,
  `[UHID]`, …) before anything reaches the LLM or a rejection-reason memory store.
- **`web/`** and **`ui/app.py`** are two separate frontends over the same HTTP API;
  neither computes an amount — they only format what the API returned.
- **`mcp_server.py`** is a separate, read-only server (4 tools, no write verbs) for a
  reviewer's own AI client to inspect flagged cases.

## What the key requirement IDs mean

| ID | In plain terms |
|---|---|
| `FR-17` | A reviewer approves or rejects each finding, and may edit only its explanation text — never an amount. |
| `FR-19` | The dispute letter is a draft only; BillShield never sends it. |
| `FR-32`–`FR-34` | Reviewers sign in with a username/password; a signed cookie tracks who is logged in. |
| `SEC-09` | The stored letter keeps `[PATIENT]`-style tokens; only the on-screen view fills in real details. |
| `SEC-12`–`SEC-17` | Only a real reviewer session — never an API key — can approve or reject a finding, and every such request needs a matching CSRF token. |
| `SEC-21` | Uploading a case, correcting a line, running analysis, and generating a letter all require a real session too. |
| `SEC-22` | The web frontend never renders raw HTML from bill/policy/citation text, and never writes a security token to browser storage. |
| `FR-35`–`FR-40` | What the browser UI can do: sign in, upload, analyse/retry, correct a line, review, approve/reject, and view/generate the draft letter. |
| `NFR-05` | The golden-set bar: recall and precision of at least 90% on 20 labelled findings. Set up, not yet run against the real LLM. |
| `NFR-08` | One automated browser test drives upload, analysis, approve/reject, the letter flow and a mid-session re-login, against its own disposable backend. |

See [`docs/SPEC.md`](docs/SPEC.md) for the authoritative definitions.

## Project layout

```
app/            FastAPI backend: routes, rules, extraction, masking, RAG, the agent, letters
mcp_server.py   Read-only MCP server (stdio) for an external AI client
ui/             Streamlit fallback UI
web/            React frontend (primary UI), its Vitest tests, and e2e/ (Playwright)
scripts/        seed_reviewers.py, seed_samples.py
samples/        bills/ (10 golden-set bills), references/ (rate tables, policies), attack/
evals/          run_golden.py (real-LLM runner), scoring.py, golden/labels.json
tests/          Backend pytest suite (fake LLM, offline)
docs/           SPEC, POLICY, ARCHITECTURE, BRIEF, DECISIONS, EVALS, adr/
.github/        workflows/ci.yml
.claude/        Claude Code project settings, hooks, skills and agents
```
