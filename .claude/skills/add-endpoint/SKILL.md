---
name: add-endpoint
description: "Use when adding or changing a FastAPI endpoint in app/routes.py (or its schemas). Recipe that keeps the endpoint aligned with SPEC §12, SEC-01, FR-28 and FR-29."
---

Follow this recipe in order. Do not skip steps.

1. **Check SPEC §12.** Find the row for the endpoint in `docs/SPEC.md` §12: method, path, auth, request, response, errors. If there is no row, stop — never invent an endpoint; use the `spec-first` skill to propose a SPEC change.

2. **Schemas.** Add pydantic v2 request/response models in `app/schemas.py`.
   - Money fields are `int` paise, never `float` (POLICY §2).
   - Response models must never include `case_identity` fields (FR-24, POLICY §1). Only `GET /cases/{case_id}/letter` substitutes real details, in the response only (SEC-09).
   - Reviewer requests may carry `edited_explanation` but never `amount_paise` (FR-17).

3. **Route.** Add the route in `app/routes.py`.
   - Every endpoint except `/health` depends on the API-key check (SEC-01).
   - Every write (POST) also depends on `X-Actor-Id`; missing header → `400`.
   - Keep business logic out of the route: amounts come from `app/rules.py`, LLM calls from `app/agent.py` / `app/llm.py`.

4. **Guards, where SPEC lists them.**
   - State transitions checked against the machines in SPEC §4; invalid → `409` (FR-29).
   - Four-eyes: `X-Actor-Id == cases.uploaded_by` on a review → `403`, and log an audit event for the violation (SPEC §2).
   - Not found → `404`. Agent failure → `503` with `{detail, case_id}` (AI-06).

5. **Audit.** Every state change writes an `audit_events` row (FR-28): `entity_type`, `entity_id`, `actor_id`, `action`, `old_value`, `new_value`. Values are PHI-free JSON. Append-only — never update or delete audit rows. Errors log `case_id` and `error_code` only (SEC-07).

6. **Test.** Write the test named in SPEC §13 for the requirement. Cover the success path **and every error code listed in the §12 row** (e.g. `400` missing `X-Actor-Id`, `401`, `403`, `404`, `409`, `503`). Use FastAPI `TestClient` and the fake LLM (NFR-02).

7. **Run** `.venv/Scripts/python.exe -m pytest -q` and fix until green.
