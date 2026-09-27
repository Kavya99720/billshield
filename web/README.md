# BillShield web (read-only, FR-35)

A read-only React frontend: sign in, browse the review queue, and view a case's
findings grouped by confidence. There are no approve/reject controls and no letter
page in this phase (see [docs/SPEC.md](../docs/SPEC.md) FR-35, SEC-22) — that's a
later phase.

## Setup

```
npm install
npm run dev
```

This expects the BillShield API running on `http://localhost:8000` — from the repo
root:

```
python -m uvicorn app.main:app --reload
```

The API's own `.env` needs `SESSION_COOKIE_SECURE=false` for the session cookie to
work over plain `http://localhost` (see `docs/SPEC.md` SEC-16). Sign in with an
account seeded by `python scripts/seed_reviewers.py` (passwords come from
`SEED_PASSWORD_*` in `.env` — see `docs/POLICY.md` §6).

The dev server proxies `/api/*` to the backend (same origin, so the httpOnly session
cookie is sent automatically) — the browser never holds an API key.

## Test and build

```
npm test        # Vitest + React Testing Library + MSW, no real network calls
npm run build   # tsc -b type-check, then the production Vite build
```
