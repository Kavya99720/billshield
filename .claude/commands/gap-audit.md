---
description: "Audit BillShield against a production bar for a real Indian hospital/insurer deployment, and write/update docs/PRODUCTION-GAP.md."
---

Audit the current state of the BillShield repo (code, `docs/SPEC.md`, `docs/POLICY.md`, `CLAUDE.md`, tests, hooks) against what would actually be required to run this for a real Indian hospital or insurer — not the PoC bar. Be honest, not rosy: this PoC's non-negotiables (synthetic data only, human approval, letters never sent) were designed for a demo, not for production, and the audit should say so plainly wherever it's true.

Cover at least these areas, adding any other production gap you notice along the way:

1. **Auth and roles** — today: `X-Actor-Id` header, one shared API key, no user table. What real auth/authorization (patient/reviewer/admin roles, session management, per-hospital tenancy) would require.
2. **DPDP Act 2023 compliance** — consent capture and withdrawal, data residency (India-only storage/processing), data principal rights (access/correction/erasure), breach notification, and how "synthetic data only" today ports to real PHI under this law.
3. **PHI in backups and logs** — SQLite file backups, log rotation/retention, any infra-level place PHI could leak that the app-level masking (SEC-02/SEC-03) doesn't reach.
4. **Clinical/financial safety case** — what documented safety case, sign-off or liability framework a real deployment would need before a finding influences money a patient or insurer actually pays or disputes.
5. **Golden-set evals at scale** — NFR-05's 10-bill/20-item set vs. what statistical confidence a production accuracy claim needs; drift monitoring as rate tables/policies change.
6. **HL7 FHIR / insurer claim integration** — today there's no live integration (BRIEF explicitly excludes it); what connecting to a real hospital HIS/insurer TPA claims pipeline would take.
7. **Audit immutability** — `audit_events` is application-level append-only (no DB-level enforcement); what real immutability (WORM storage, hash chaining, external log shipping) would require.
8. **Rate limiting and LLM cost controls** — none exist today; what's needed to stop cost/abuse blowup at real traffic and to bound spend per case.
9. **Observability** — no metrics/tracing/alerting today beyond basic error logging (SEC-07); what's needed to run this as a real service.
10. **Postgres and migrations** — SQLite with no migration tool (schema changes are ad hoc); what moving to Postgres with real migrations (Alembic or similar) requires, and what breaks in the current code when you do.
11. **Secrets rotation** — `.env`-only secrets today (SEC-08); no rotation, no secret manager, no per-environment separation.
12. **Hooks are guardrails, not a sandbox** — `.claude/hooks/*.py` (SEC-10) block edits to protected paths during development, but they are not a security boundary for a running service; state this distinction explicitly.
13. **Deployment and health checks** — `/health` (FR-21) exists but there's no real deployment story (containerization, readiness vs. liveness, zero-downtime deploys, backups/restore drills).
14. **Incident response** — no runbook, on-call, or breach-response process exists.

## How to do it

1. Read `docs/SPEC.md`, `docs/POLICY.md`, `CLAUDE.md`, and skim the actual code/tests/hooks that exist so far — don't audit from memory of the docs alone.
2. For each area above, write:
   - **Gap** — the concrete, specific thing missing or insufficient today, citing the SPEC/POLICY section or code path that shows the current (PoC-level) state.
   - **Blocking or deferrable** — whether this must be solved before any real patient/financial data can touch the system, or whether it can reasonably wait past a first pilot.
   - **Rough effort** — a size estimate (e.g. S/M/L/XL, or person-weeks), stated as a rough order of magnitude, not a committed estimate.
3. Do not soften findings to make the project look more done than it is. If something in SPEC/POLICY reads as production-ready but isn't (e.g. "audit is append-only" doesn't mean tamper-proof), say so.
4. Write the result to `docs/PRODUCTION-GAP.md`. If the file already exists, read it first and update it in place (preserve any human-added notes/decisions you find there rather than silently discarding them); otherwise create it fresh with a short intro explaining its purpose and scope, then one section per area, then a summary table (area | blocking/deferrable | rough effort).
5. This command only writes `docs/PRODUCTION-GAP.md` — it does not change SPEC, POLICY, CLAUDE.md or any code. If the audit surfaces something that should become a real SPEC requirement, note that as a recommendation in the gap doc rather than editing SPEC directly.
