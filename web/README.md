# BillShield web

A React frontend, **the primary UI** (`ui/app.py`/Streamlit remains as a fallback): sign
in, upload a bill, run or retry analysis, correct a bill line, browse the review queue,
view a case's findings grouped by confidence, approve or reject a proposed finding, and
generate/view the draft dispute letter (`docs/SPEC.md` `FR-35`–`FR-40`, `SEC-22`).

There is still no photo/OCR upload, letter-sending, or admin pages here — those are out
of scope per `docs/SPEC.md` (§1) and not planned for this frontend. Uploading a
structured JSON or text-PDF bill (FR-38) *is* supported, same as Streamlit.

There is also no page listing "cases I uploaded" outside the review queue — `GET
/review-queue` only lists cases already `analysed`/`analysis_partial`/`in_review`
(`DECISIONS.md` #30, #43). A case you just uploaded (still `uploaded`, `extracted`,
`approved` or `letter_ready`) is reachable only via the direct `/cases/:id` link the
upload page already takes you to.

## Setup

```bash
npm install
npm run dev
```

This expects the BillShield API running on `http://localhost:8000` — from the repo
root:

```bash
python -m uvicorn app.main:app --reload
```

The API's own `.env` needs `SESSION_COOKIE_SECURE=false` for the session cookie to
work over plain `http://localhost` (see `docs/SPEC.md` `SEC-16`). Sign in with an
account seeded by `python scripts/seed_reviewers.py` (passwords come from
`SEED_PASSWORD_*` in `.env` — see `docs/POLICY.md` §6), and load the sample rate
tables/policies with `python scripts/seed_samples.py` so there's a case to review.

The dev server proxies `/api/*` to the backend (same origin, so the httpOnly session
cookie is sent automatically) — the browser never holds an API key.

## What you can do here

- **Sign in / sign out** (`FR-32`–`FR-34`).
- **Upload a bill** (`/upload`, `FR-38`): pick a policy from `GET /policies` and a
  `.json` or `.pdf` bill file. JSON is parsed and PDF is base64-encoded client-side and
  nothing else — the bill's content is never rendered on screen, only the server's
  response (the new case, or an error). Lands on `/cases/:id` on success.
- **Analyse / retry** (case detail, `FR-39`): an "Analyse" button appears while a case is
  `extracted`, and "Retry analysis" while it's `analysis_partial` — exactly the two
  statuses the API accepts. A 503 (no LLM available) still refetches the case, since the
  rules findings are kept either way; the "rules-only, no AI explanation" badge follows
  whatever status comes back.
- **Correct a bill line** (case detail, `FR-40`): shown on every status the API allows a
  correction from. Each of the three paise fields is optional — leave it blank to keep
  it unchanged — and only digits are accepted. A warning explains when submitting will
  supersede the run's proposed findings and start a new analysis run.
- **Review queue** (`/cases`): every case awaiting a first or further review, each row
  showing its headline overcharge total.
- **Case detail** (`/cases/:id`): findings grouped into "Sure" and "Needs review"
  sections, each with its citation and (once an agent run has completed) its plain-
  English explanation.
- **Approve / reject** (`FR-36`): every finding still `proposed` gets an Approve button
  (with an inline confirm step) and a Reject button (enabled once you've typed a
  reason). Both send a CSRF-protected request and refresh the page from the server's
  own response — this UI never decides for itself whether a review is allowed; a
  four-eyes violation, a wrong role, or an invalid state all just show the server's own
  message in place.
- **Draft letter** (`FR-37`): once a case has no findings left to review and at least
  one was approved, a "Generate letter" button appears; the resulting letter renders as
  plain text, never HTML, under the same "draft only, we never send this" notice the
  Streamlit UI shows.

Nothing here computes, sums, or edits a rupee amount (`POLICY.md` §2) — every `_paise`
value is exactly what the API returned, formatted for display only.

## Test, build, and end-to-end

```bash
npm test                          # Vitest + React Testing Library + MSW, no real network calls
npm run build                     # tsc -b type-check, then the production Vite build
npx playwright install chromium   # one-time browser download, not committed to the repo
npm run e2e                       # Playwright browser end-to-end test (NFR-08)
```

`npm run e2e` (equivalently `node e2e/prepare-run.mjs && npx playwright test`) starts
its own throwaway backend rather than talking to whatever you have running on `:8000`:

- a **second uvicorn on port 8001**, pointed at a fresh SQLite file under the gitignored
  `web/.e2e/` directory — never `billshield.db`;
- a **fresh random `SESSION_SECRET`** and three fresh random `SEED_PASSWORD_*` values
  for that run only — never anything from your `.env`;
- `CLAUDE_BIN` pointed at a path that doesn't exist, so analysing a case fails fast
  into `analysis_partial` (the deterministic rules findings are still computed and
  kept, per `AI-06`) with **no network call and no dependency on a real model**.

The test signs in as the seeded synthetic accounts and, **through the browser itself**
(not a direct API call), uploads a synthetic sample bill
(`samples/bills/demo_private_bill.json`) at `/upload` and clicks Analyse — which always
lands in the 503/`analysis_partial` path since no LLM is reachable. Between uploading
the first case and reviewing it, it logs out and signs back in as a different seeded
identity in the same tab, exercising the CSRF-refresh-on-re-login fix (`DECISIONS.md`
#38, #44). It then approves every finding on that case (checking that the totals shown
never move — approving a finding doesn't change them, only its own status does),
generates and views that case's draft letter, and confirms a second case's four-eyes
refusal. It reviews only the two cases it uploads for itself in that run. The throwaway
database is removed after the run on a best-effort basis; anything a run's teardown
couldn't remove (Windows can briefly hold the file open) is swept by the next run's
setup step, so nothing lingers indefinitely.

## Project layout

```
src/api/        Typed fetch client, TanStack Query hooks, response types
src/auth/       Session state (in-memory CSRF token, SEC-22) and the route guard
src/pages/      LoginPage, UploadPage, CasesPage, CaseDetailPage
src/components/ Shared layout and error display
src/test/       MSW handlers/server and Vitest setup for the unit test suite
e2e/            Playwright end-to-end test and its throwaway-backend harness
```
