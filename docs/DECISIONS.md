# BillShield — Grilling Decisions Log

Decisions from the pre-spec grilling session on `docs/BRIEF.md`. Each entry: question, decision, date.

---

### 1. Data sources for rate tables and policy documents
**Decision:** Hand-author synthetic data modelled on real structure: synthetic PMJAY-style package rate table (~40 items, package codes, names, rates, inclusions), synthetic CGHS-style rate list (~40 items), and 3 synthetic private policies (room-rent cap as % of sum insured, consumables exclusion, co-pay, sub-limits for cataract/knee replacement). Every file marked SYNTHETIC in its header. All amounts stored as integer paise.
**Date:** 2026-09-25

### 2. Duplicate line-item detection
**Decision:** Deterministic, in `app/rules.py`, not the LLM. Same description + same rate + same service date appearing more than once = `possible_duplicate`, confidence `needs_review`. Same item on different days is never flagged as duplicate. `check_arithmetic` (qty × rate = amount, and line totals = bill total) also runs in `rules.py` for every line. The agent only reads and explains rules.py results — it never decides amounts.
**Date:** 2026-09-25

### 3. Package vs. itemised billing
**Decision:** Package matched only by explicit procedure/package code on the bill, never guessed by the LLM; no code or multiple matches → `package_match_needs_review`. When matched, all line items under the package's inclusion list are summed and compared to the package rate as one finding; items billed separately despite being package-inclusions get their own flag. No double counting: every paise of overcharge is attributed to exactly one finding. Line-level findings inside a package are shown as supporting evidence under the package finding; the total overcharge summary is computed in `rules.py` from non-overlapping findings only.
**Date:** 2026-09-25

### 4. Partial insurance cover — proportionate deduction
**Decision:** Simple room-rent cap breach flagged on the room-rent line for all policies. Proportionate deduction (room rent over cap scales down associated charges) implemented for one synthetic private policy only, as one documented formula in `rules.py`: ratio = eligible/actual daily room rent, applied to doctor fees, nursing, OT, investigations (never medicines or implants). Shown as a separate finding type `estimated_proportionate_deduction`, confidence `needs_review`, explained as an estimate of insurer deduction (not a hospital overcharge), never added to the overcharge total, formula and source clause cited in every instance.
**Date:** 2026-09-25

### 5. Missing / unmatched rate lines
**Decision:** Three-way handling, all excluded from the overcharge total: (1) unmatched lines checked against policy exclusion clauses via `search_policy`; an exclusion match → `possible_non_payable`, confidence `needs_review`, citing the exact clause, amount = full line amount from the bill (never computed by the LLM). (2) Vague lines (misc/sundry/other/unitemised service charges) → `request_itemisation`, excluded from overcharge total. (3) Everything else unmatched → `not_checked: N items, ₹X`, informational only, excluded from both the overcharge total and the golden-set recall/precision metric.
**Date:** 2026-09-25

### 6. Failure mode — LLM down / API failure
**Decision:** One retry with backoff, then hard fail of the agent step only. `rules.py` findings are always computed and stored first, independent of the LLM. On agent failure: case status `analysis_partial`, API returns 503 with `{detail, case_id}`, UI shows deterministic findings with a "rules-only, no AI explanation" badge and a Retry button. Never show truncated agent output as final. Errors logged with `case_id` and `error_code` only, never bill text or PHI. LLM calls go through `app/llm.py` with a 120s timeout, provider swappable in one place (Claude CLI on Pro plan now, API key later).
**Date:** 2026-09-25

### 7. Failure mode — bad extraction
**Decision:** Hard gate in `rules.py` before matching/findings run. Input formats: structured JSON and text-based PDF only (no scans). Deterministic parsing first, LLM as fallback only for messy columns — its output must still pass the gate. Gate checks: sum of line amounts == printed grand total (tolerance ≤100 paise), and every line qty × rate == amount. On failure, case status `extraction_mismatch`, no matching/findings run. Reviewer corrects lines in the UI; every correction stored as an audit event (who, which line, old/new value); gate re-runs after correction. Extraction robustness has its own test set (awkward bills), measured separately from the overcharge golden set.
**Date:** 2026-09-25

### 8. RAG / citation accuracy
**Decision:** Rates are structured exact lookups by package/procedure code (no RAG, no embeddings). RAG (BM25 only) used solely for policy clauses, and `search_policy` searches only the policy document attached to the current case (filtered by doc_id and scheme), never other policies. Every rate/policy document has effective_from/effective_to; only the version valid on the admission date is used. Metadata-only matches (no exact code) are `needs_review`. Every citation shown to the reviewer includes the verbatim source chunk with document title, section, and version — never an LLM paraphrase.
**Date:** 2026-09-25

### 9. PHI masking mechanics
**Decision:** File `app/masking.py`. Two passes: (1) replace every known value from the case's own structured fields (patient name and parts, UHID, phone, Aadhaar, address, exact dates) wherever it appears in any text, case-insensitive; (2) regex pass for Aadhaar, Indian phone numbers, email, UHID patterns. Tokens: `[PATIENT]`, `[UHID]`, `[PHONE]`, `[AADHAAR]`, `[EMAIL]`, `[ADDRESS]`, `[DATE]`. Doctor and hospital names are not patient PHI and stay. Exact dates sent to the LLM become day offsets (day 1, day 2...); `rules.py` uses real dates locally. Outbound guard in `app/llm.py` re-scans every payload for known values and patterns and blocks the call if anything is found (`error_code: phi_guard_blocked`). Tests include a bill with PHI hidden in line descriptions (`samples/attack/`).
**Date:** 2026-09-25

### 10. Prompt injection defense
**Decision:** Three layers: (1) bill/policy text sent inside `<bill_data>`/`<policy_text>` tags with a system prompt stating tagged content is data only; (2) capability-based — agent tools cannot approve/reject/finalize anything, only propose; confidence for deterministic finding types (arithmetic, duplicate, package, room-rent cap, rate difference) is `sure`, set entirely by code; confidence for LLM/RAG-dependent findings (`possible_non_payable`, `package_match_needs_review`, proportionate deduction) is `needs_review`; the LLM cannot raise a label and never emits a numeric confidence score; (3) a deterministic detector in `rules.py` flags phrases like "ignore previous instructions" and raises `suspicious_instruction_in_document` for the reviewer. `samples/attack/` includes an injected bill line and a poisoned policy clause; tests assert both end as pending/never approved, with the warning raised.
**Date:** 2026-09-25

### 11. Scope — MCP server
**Decision:** MCP server stays in scope as a core requirement (not a stretch goal), part of Definition of Done. Build order: core pipeline + Streamlit demo first, MCP server after. Read-only, 4 tools: `list_flagged_cases`, `get_findings`, `search_rates`, `get_stats`. Runs locally over stdio for the reviewer's own AI client — no network auth for the PoC. Returns only masked data (`patient_ref`, never name/UHID/phone). Test asserts no tool name contains write verbs. Added as 5th success metric (see #12).
**Date:** 2026-09-25

### 12. Success metrics — measurement method
**Decision:**
1. Golden set: 10 bills, 20 labelled overcharges covering every finding type. Bar: recall ≥90% (18/20, matching type + bill_line_id + amount_paise) AND precision ≥90%. Two runners: `pytest` with a fake LLM in CI (deterministic, offline), and `evals/run_golden.py` with the real LLM writing results to `docs/EVALS.md`.
2. "Zero invented amounts" reframed as structural invariant: every `amount_paise` must reference a `bill_line_id` or `rate_entry_id`, enforced in schema and tested.
3. "Every finding has a citation" as schema-level assertion: every finding has a non-null citation with source document, section, and version.
4. Timing: scripted demo timed manually; automated check via `time.perf_counter` in the end-to-end test (no new dependency), fake-LLM run must complete under 10s.
5. MCP metric: test lists tools, asserts no write verbs, and asserts no PHI patterns in any tool output.
**Date:** 2026-09-25

### 13. Demo script
**Decision:** Timed 3-minute core demo (upload → dispute letter) + separate ~30s MCP coda (queried from Claude Code via `/mcp`) not folded into the timed budget. Script: (1) upload golden bill with 3 findings — one `sure` arithmetic/duplicate, one `sure` room-rent cap, one `needs_review` policy exclusion; (2) show summary card "You may be overcharged ₹X" computed by `rules.py`, each finding showing bill line, rule, and verbatim citation; (3) reviewer approves two, rejects the exclusion finding with a reason; (4) re-run the agent to show the rejection reason recalled from memory and reflected in its explanation; (5) generate dispute letter from approved findings only, narrate "this letter is not sent; a human sends it"; (6) briefly show the injected-bill warning from `samples/attack/`.
**Date:** 2026-09-25

---

## Grilling session: services.py SPEC change (SEC-11 writer, audit entity types, FR-26 policy limits)

### 14. `case_identity` writer and missing patient name
**Decision:** `services.create_case` is the only caller of a new `masking.store_identity` (the sole writer of `case_identity`, alongside the two existing readers `masking.load_identity` and `letters.render_for_view` — SEC-11). A row is written whenever any identity field (name, UHID, phone, Aadhaar, address, DOB) is present on the extracted bill; `patient_name` defaults to `""` when absent — masking pass 1 already skips empty values, so the other fields stay protected by pass 1 and pass 2 covers the rest. No identity field at all → no row written.
**Date:** 2026-09-26

### 15. Audit payload shape for admin loads (FR-26/FR-28)
**Decision:** `audit_events.entity_type` gains `rate_table`|`policy`. Each load audits `entity_id` = the newly created row's id, `old_value = null` (a create), `new_value` = non-PHI schema metadata already public in the table itself: `{scheme, name, version, entry_count}` for a rate table, `{scheme, title, version, chunk_count, has_limits}` for a policy.
**Date:** 2026-09-26

### 16. `policy_limits` bounds when loaded via FR-26
**Decision:** No new constraints beyond the existing `PolicyLimits` CHECKs: `room_rent_cap_per_day_paise` ≥0, `room_rent_cap_percent_of_si` 0–100, `copay_percent` 0–100 — zero is allowed in all three (e.g. copay_percent=0 is a real, common case). Exactly one of the two cap forms must be given, matching the schema-level CHECK. Any int expected as a bool, or any float anywhere, is rejected (money policy, integers only).
**Date:** 2026-09-26

### 17. `sublimits` key validation
**Decision:** `sublimits` is validated only as `{non-empty str: int ≥0}` — no cross-check against loaded `rate_entries.code`, since SPEC defines no code-format contract and a rate table need not be loaded before its policy.
**Date:** 2026-09-26

---

## Grilling session: UI support SPEC change (GET /policies, gate_reasons, totals)

### 18. Zeroed vs null totals before analysis
**Decision:** `GET /cases/{case_id}` always returns a populated `totals` object (from `rules.compute_totals`), never null. Before any findings exist (statuses `uploaded`, `extracted`, `extraction_mismatch`), it is simply all zeros — `compute_totals` already handles zero findings safely, so no special-casing is needed in the schema or the UI.
**Date:** 2026-09-27

### 19. `gate_reasons` only reflects the current failure
**Decision:** `gate_reasons` is non-empty only when the case's current status is `extraction_mismatch`; it is `[]` for every other status. The case's stored status already reflects the last gate run, so re-deriving reasons only matters when that run failed — avoiding any risk of a "live re-run" appearing to diverge from the stored status.
**Date:** 2026-09-27

### 20. `GET /policies` scope
**Decision:** `GET /policies` requires only the API key (no `X-Actor-Id`, matching other read endpoints) and returns every policy's metadata (id, scheme, title, version, effective dates) with no `?scheme=` filter — the upload UI needs to see all schemes to let the user pick the one matching their bill, and a filter param isn't used anywhere else in §12.
**Date:** 2026-09-27

---

## Grilling session: `compute_totals` per-line double-count fix

### 21. Which totals the "at most once per line" rule binds
**Decision:** The rule binds only `headline_paise` and `possibly_also_paise` — the two totals computed by summing across a *set* of finding types (`HEADLINE_TYPES`, `POSSIBLY_ALSO_TYPES`). Those are the only totals where two different finding types on the same bill line could both count and double the line's paise (e.g. `possible_duplicate` + `possible_non_payable` on the same unmatched line). `proportionate_deduction_paise`, `itemisation_paise` and `not_checked_paise` are each computed over a single type via `of_type()`, and `run_all_rules` already dedupes by `(bill_line_id, type)`, so a single type can never produce two findings on one line — no cap needed there.
**Date:** 2026-09-27

### 22. Cap-at-max vs sum-with-dedup trade-off
**Decision:** Each bill line's contribution to `headline_paise`/`possibly_also_paise` is capped at that line's single largest qualifying finding amount, not the sum of all its qualifying findings. If a line genuinely carries two distinct issues (e.g. a duplicate charge and a separately non-payable item), the total under-represents it — but every individual finding still appears in the findings list and letter for the reviewer to see and act on separately; only the aggregate total avoids counting the same paise twice. This matches FR-16's existing principle that every paise of overcharge is attributed to exactly one finding. Findings with `bill_line_id IS NULL` are unaffected and continue to count individually, since there is no line to cap by.
**Date:** 2026-09-27

### 23. Letter total and the cross-total per-line ceiling
**Decision:** (1) `letter_total` (FR-19) uses the same per-line capping as `compute_totals`, over approved findings only, so with every counted finding approved the letter total always equals `headline_paise + possibly_also_paise` — the UI and the letter can never disagree. (2) Across the two totals, a line's `possibly_also` contribution is `max(0, largest possibly_also amount on the line − that line's headline contribution)`, so `headline + possibly_also` for a line never exceeds its billed amount (e.g. `rate_above_schedule` + `possible_duplicate` on one line counts the line's billed amount at most once). Carve-out: a matched package's procedure line may exceed its own billed amount, because `package_overcharge` spans the procedure line and its inclusion lines (FR-09); its ceiling is the package's billed sum, and FR-09 amounts are left unchanged (clamping them would break FR-09/FR-16/FR-31).
**Date:** 2026-09-27

---

## Grilling session: Phase A — reviewer sessions replace client-set `X-Actor-Id`

### 24. Password hashing library
**Decision:** `hashlib.scrypt` (stdlib), not `argon2-cffi`/`bcrypt` (neither installed). Zero new dependency (NFR-01, POLICY §7). Parameters (`N`, `r`, `p`) are stored in the hash string itself (`scrypt$N$r$p$<salt>$<hash>`) so tests can use cheap parameters while production keeps strong ones, without a schema change.
**Date:** 2026-09-27

### 25. Scope of the API-key + X-Actor-Id path
**Decision:** Closed immediately, not deferred. `POST /cases`, line correction, `/analyse` and `POST /letter` become session-only (SEC-21); the API key + `X-Actor-Id` header path survives only on `/admin/rate-tables` and `/admin/policies`, which are script/admin-only and never touch the four-eyes rule. This removes the gap where an API-key holder could upload a case under an invented `uploaded_by` and later review it as a real reviewer — closing it now, rather than as a later phase, since the four-eyes rule is otherwise only cosmetic for as long as any actor identity is self-declared.
**Date:** 2026-09-27

### 26. Four-eyes requires a known uploader identity
**Decision:** `services.review_finding` now also checks that `cases.uploaded_by` matches an existing `reviewers.username`; if not, the review is refused with `403` ("uploader unknown") rather than allowed to proceed. Without this, a case whose `uploaded_by` is not a real reviewer (e.g. seeded directly, or from before this SPEC change) could be reviewed by anyone, since there is no real uploader identity to compare against.
**Date:** 2026-09-27

### 27. Login rate-limit scope — known PoC limitation
**Decision:** SEC-19's lockout (`LOGIN_MAX_FAILURES` per `LOGIN_WINDOW_MINUTES`) is keyed by username only, not by IP or session. This is intentionally simple for the PoC, but it means an attacker who knows (or guesses) a reviewer's username can lock that reviewer out of the demo by repeatedly failing their login, without needing the password. Per-IP or per-connection limiting is out of scope for Phase A and is noted as future work if this moves beyond a PoC.
**Date:** 2026-09-27

### 28. Session transport and CSRF
**Decision:** A signed (`HMAC-SHA256`), httpOnly, `SameSite=Strict` cookie (`bs_session`), not a bearer token in a header — the planned React frontend can't safely hold either an API key or a long-lived bearer token in JS-accessible storage, and `SameSite=Strict` already blocks the classic cross-site form-based CSRF vector. A `X-CSRF-Token` header (HMAC of the session token, returned once at login/`/auth/me`) is still required on every state-changing session request, guarding against any subrequest a same-site but attacker-controlled page could still trigger with the cookie attached automatically.
**Date:** 2026-09-27

### 29. Login failure disclosure and timing
**Decision:** Every login failure — unknown username, wrong password, inactive account — returns the identical `401` body. An unknown username still runs a full `scrypt` hash against a fixed dummy hash before rejecting, so a timing side-channel can't distinguish "no such user" from "wrong password" (SEC-18).
**Date:** 2026-09-27

---

## Grilling session: Phase B — read-only React frontend

### 30. `/cases` list source: queue + per-case totals, not a new endpoint
**Decision:** `web/`'s case list calls `GET /review-queue` for the row set, then one `GET /cases/{id}` per row to show `totals.headline_paise` — no backend change, since `CaseOut` (the queue's row shape) carries no totals and there is no SPEC-listed "list all cases" endpoint. This means cases outside the queue (`uploaded`, `extracted`, `approved`, `letter_ready`) don't appear in the list; they're reachable only by navigating directly to `/cases/:id`. The N+1 request pattern is accepted at PoC scale (a handful of demo cases); a real "list cases with totals" endpoint is future work if the list view needs to scale or needs those extra statuses.
**Date:** 2026-09-28

### 31. npm dependency set
**Decision:** React + TypeScript + Vite, React Router for routing, TanStack Query for server-state caching, MSW for test-time API mocking — the same shape as most small React SPAs, and each library earns its place: Query avoids hand-rolled fetch/loading/cache state, MSW lets the Vitest suite mock the FastAPI responses without a real server or the fake LLM. No CSS framework, no state-management library beyond Query — none is needed for three read-only pages. Pinned by `web/package-lock.json`; anything else needs the same approval as a new Python dependency (POLICY §7).
**Date:** 2026-09-28

### 32. CSRF token lifetime in the browser
**Decision:** The CSRF token lives only in React state (from `GET /auth/me` or the `POST /auth/login` response), never in `localStorage`/`sessionStorage` (SEC-22). A page reload loses it and re-fetches it via `/auth/me`, which the session cookie (httpOnly, survives reloads) still authenticates. This trades a little state-loss-on-reload inconvenience for never persisting a security token in JS-readable storage, where an XSS bug would otherwise be able to read and exfiltrate it.
**Date:** 2026-09-28

### 33. Money formatting without float math
**Decision:** `formatPaise` never divides by 100 in floating point. It splits the integer paise into a rupee integer part and a two-digit paise remainder using integer `Math.trunc`/`%`, builds an exact decimal string (`"1500.00"`), and only then hands that string to `Intl.NumberFormat('en-IN', {style:'currency', currency:'INR'})` for locale grouping/symbol — `Intl.NumberFormat.format` accepts a string and parses it exactly, so no float rounding ever touches a money value, matching POLICY §2's paise-only rule even though this is display-only code that never computes an amount.
**Date:** 2026-09-28

---

## Grilling session: Phase C — review actions, letter view, Playwright E2E

### 34. Totals don't change on approval — what the E2E asserts
**Decision:** `rules.compute_totals`/`_capped_per_line_sum` (app/rules.py) sum over every current-run finding regardless of `status`, so approving or rejecting a finding never changes `totals.headline_paise`/`possibly_also_paise`. `app/` is out of scope for Phase C, so this isn't changed here. The NFR-08 E2E test instead asserts, after each approval, that (a) the reviewed finding's own status changes to "approved" and (b) the totals shown after the refetch still equal the totals from a fresh `GET /cases/{id}` fetched independently via the API — proving the UI redraws from a real refetch and never computes its own total. Once every finding on the case has been approved, the case's own status is asserted to have reached `approved` (§4), which is also the FR-37 letter-generation gate. A future SPEC change could make totals status-aware if a real reviewer workflow needs it; that's out of scope here.
**Date:** 2026-09-28

### 35. "Generate letter" visibility follows the case state machine, not "≥1 approved"
**Decision:** `services.generate_letter` (app/services.py:507) raises `409` unless `case.status == "approved"` — which per §4 only happens once every finding in the run has left `proposed` (approved or rejected) and at least one is approved. The web UI shows "Generate letter" only when `case.status === "approved"`, and the letter view (fetching `GET /cases/{id}/letter`) only when `case.status === "letter_ready"`. This avoids a control that predictably 409s while other findings are still pending, and needs no client-side rule beyond reading the case status the API already returns.
**Date:** 2026-09-28

### 36. NFR-08 E2E isolation: throwaway DB, no LLM, per-run secrets
**Decision:** The Playwright test never touches `billshield.db` or the developer's `.env`. Its own `webServer` starts a second uvicorn (port 8001) with `DATABASE_URL` pointed at a fresh, gitignored `web/.e2e/e2e-<runId>.db`, a per-run random `SESSION_SECRET` and three `SEED_PASSWORD_*` values (so all three seeded accounts — two reviewers, one uploader — exist for the run, even though the test itself only acts as two of them), and `CLAUDE_BIN` pointed at a nonexistent path. `POST /cases/{id}/analyse` then fails the LLM step immediately (`ClaudeCliProvider.complete` can't spawn the binary), landing the case in `analysis_partial` with the rules findings intact per AI-06/§4 — exactly what the test needs to review its case's `sure` and `needs_review` findings, with no network call and no dependency on a real model (staying within NFR-02's offline spirit for this suite, even though NFR-02 itself only binds pytest). Approving every proposed finding on the first case (rather than just one) lets that case reach `approved` and exercise the FR-37 letter flow too, not just FR-36. The run's secrets and db path are generated once by a plain Node script, `e2e/prepare-run.mjs`, run before `playwright test` itself (via the `e2e` npm script) — not inside `playwright.config.ts`'s own module body, because Playwright reloads that config independently in the root process, in each test worker, and in `globalTeardown`, so any value generated there directly would differ across them. `prepare-run.mjs` writes `web/.e2e/run-info.json`, which the config, the spec and the teardown all read back instead. Teardown removal of the throwaway db (and its `-wal`/`-shm`/`-journal` siblings) is best-effort with generous retries, logged rather than failing the run on error: on Windows, the backend process can hold the SQLite file open noticeably longer than Playwright's own webServer-stop sequence takes to return, so a file that resists a first attempt is deleted instead by the next run's `prepare-run.mjs` sweep — never left indefinitely, but also never a reason to fail a passing test run.
**Date:** 2026-09-28

### 37. Approve/reject UI mechanics
**Decision:** Approve uses an inline confirm (a second "confirm approve" click state) rather than `window.confirm`, since jsdom's confirm stub is an extra test seam for no real benefit and an inline confirm is trivially assertable in Vitest/RTL and in Playwright alike. Reject and Approve buttons are shown for every `proposed` finding regardless of the signed-in user's role or case relationship — the UI never pre-computes four-eyes or role eligibility; the server's `403` is the sole authority, shown verbatim per finding via the existing `ErrorMessage` convention. The reject textarea carries a placeholder note ("Do not include patient names, IDs or other identifying details — reasons are masked before storage, but keep them free of PHI as a matter of habit") — not enforced client-side, since FR-18 already masks server-side; it's a habit nudge only. The letter view renders the SEC-09-filled `content` in React state only (no `<textarea>` prefill, no download link, no email/share action) alongside the exact backend notice string ("Draft only — BillShield never sends this letter; you send it yourself.") reused from `ui/app.py`.
**Date:** 2026-09-28

---

## Grilling session: Phase D — CSRF re-login bug, then upload/analyse/correct-line parity

### 38. Root cause of the stale-CSRF-after-re-login bug, and the fix
**Decision:** `AuthProvider.logout()` called `queryClient.setQueryData(ME_KEY, undefined)`, which is a no-op in TanStack Query v5 — it does not clear the cached value. The following `removeQueries({queryKey: ME_KEY})` detaches the query from the cache, but the `useQuery` observer `AuthProvider` itself holds stays mounted and keeps rendering the last resolved value (the previous user's `MeOut`, including their `csrf_token`), since nothing told React to re-render with a new value. A subsequent `login()` as a different user wrote the new `MeOut` into a *fresh* cache entry the observer never subscribed to. The result: after logout + re-login as a different user in the same tab, `useAuth().me.csrf_token` kept the *first* user's token, so the next `X-CSRF-Token` header was checked against the new session's token and rejected with 403 (SEC-17) — until a full page reload rebuilt the `QueryClient` and forced a fresh `/auth/me` fetch. A second, related defect: because `query.data` never actually changed, `RequireAuth` never observed `isAuthenticated` go false, so logout didn't redirect to `/login` at all in the buggy code (confirmed by the regression test failing at that exact step before the fix).
**Fix:** the `["me"]` query's data type becomes `MeOut | null` (never `undefined` once a session has existed in this tab); `logout()` sets it to `null` (a real value the observer reacts to) instead of `undefined`; both `login()` and `logout()` also remove every other cached query (`removeQueries({predicate: q => q.queryKey[0] !== "me"})`) and clear the mutation cache, so no case/review-queue/letter data or in-flight mutation state from one user's session can leak into the next user's session in the same tab. `queryClient.clear()` was rejected as the blunt-instrument fix because it would also detach the `["me"]` observer itself, reproducing the same class of bug.
**Date:** 2026-09-28

### 39. Scope: React gains upload, analyse, and line correction (new FR-38–FR-40)
**Decision:** `web/` becomes the primary UI; `ui/app.py` (Streamlit) stays as a fallback, unchanged. Three new requirements cover the parity gap: FR-38 (`/upload` page: policy picker + `.json`/`.pdf` file input, `POST /cases`), FR-39 (Analyse/Retry on case detail, the `analysis_partial` badge, `POST /cases/{id}/analyse`), FR-40 (a line-correction form on case detail, `POST /cases/{id}/lines/{line_id}/correct`, `gate_reasons` shown as plain text). FR-35 is revised to list the new page/route and the header's new "Upload" link. No change to `app/`, `tests/`, or any `.py` file — every endpoint these features call already exists and is unchanged.
**Date:** 2026-09-28

### 40. Upload: parse/encode only, never preview or render the bill client-side
**Decision:** For `.json` files the client does `JSON.parse` and posts `{policy_id, bill}`; for `.pdf` it base64-encodes via `FileReader` and posts `{policy_id, pdf_base64}`. A `JSON.parse` failure is shown as a local, client-only error and no request is sent. The parsed/decoded bill content is never rendered on screen at any point — only the server's response (the new case's id/status, or an error `detail`) is shown. This avoids ever displaying unmasked bill text (which may carry PHI in a line description) before the server has had a chance to process and mask it, and keeps the upload page simple: it is a conduit to the existing extraction pipeline in `services.upload_case`, not a second parser.
**Date:** 2026-09-28

### 41. Analyse/Retry: button visibility follows the server's state machine exactly
**Decision:** The Analyse button shows only when `case.status === "extracted"` (labelled "Analyse") or `"analysis_partial"` (labelled "Retry analysis") — the only two statuses `services.analyse` accepts (`app/services.py:350`); everything else would 409. It disables while its request is in flight, with a caption noting analysis can take a few minutes (AI-02's 120s timeout + one retry). On both a `200` and a `503`, the case and review-queue queries are refetched, since a `503` still moves the case to `analysis_partial` server-side with the rules findings kept (AI-06) — the client must refetch to see it, since the 503 body itself carries no `CaseDetailOut`. The "rules-only, no AI explanation" badge is shown whenever `case.status === "analysis_partial"`, regardless of whether that status was just reached by this request or already persisted. This mirrors the FR-36/FR-37 principle (DECISIONS #35, #37): the UI never predicts a valid transition, it only reads the state the server already returned.
**Date:** 2026-09-28

### 42. Line correction: shown on all five API-allowed statuses, with a supersede warning, no client-side approved-finding pre-check
**Decision:** The correction form is shown whenever `case.status` is one of the five `services.correct_line` allows: `extraction_mismatch`, `extracted`, `analysed`, `analysis_partial`, `in_review` (`app/services.py:310-315`) — a superset of Streamlit's "only right after a failed gate" behaviour, so a reviewer can fix a line later in the case's life without falling back to Streamlit. For the latter four statuses (where a correction would supersede the run's proposed findings, bump `analysis_run`, and reset the case to `uploaded`), a plain-text warning explains this consequence before submission. The UI does not pre-check whether an approved finding already exists in the run (which would make the server return `409`) — it just submits and shows the server's `409 "cannot correct a line while an approved finding exists in this run"` verbatim, the same "server is the sole authority" pattern as FR-36 (DECISIONS #37). Inputs: each of `amount_paise`/`quantity`/`rate_paise` is an optional text field, **blank meaning "unchanged"** (replacing Streamlit's `-1` sentinel, which is a less obvious convention for a first-time user of this UI) and accepting only `/^\d+$/` — integer paise, never a rupee value or float math (POLICY §2). Submit is enabled only once `reason` is non-empty (trimmed) and at least one of the three fields has a value; only the changed fields plus `reason` are sent in the body.
**Date:** 2026-09-28

### 43. Cases list still doesn't show "my uploads" outside the review queue — documented, not built
**Decision:** Extends DECISIONS #30: `GET /review-queue` still only returns `analysed`/`analysis_partial`/`in_review` cases (`services.review_queue`, `app/services.py:530-533`); there remains no endpoint for "cases actor X uploaded, in any status." Phase D does not add one — `app/` is out of scope for this phase, and a freshly uploaded case is never lost regardless, since `/upload`'s success handler navigates straight to `/cases/:id`. The gap (a case sitting in `uploaded`, `extracted`, `approved`, or `letter_ready` has no list view, only a direct link) is documented in `web/README.md`, same as #30. A future SPEC change could add a "my cases" endpoint if this needs to scale past demo use.
**Date:** 2026-09-28

### 44. NFR-08 revised to drive upload and analyse through the browser, including a real re-login
**Decision:** `web/e2e/review.spec.ts`'s API-only `uploadAndAnalyse` helper is replaced with real browser interaction: `page.goto("/upload")`, selecting the policy, `setInputFiles` on the file input, and clicking Upload, then clicking Analyse and asserting the 503 alert text and the `analysis_partial` badge — for both case A (as `uploader-1`) and case B (as `reviewer-1`). A logout-then-login-as-a-different-user step is added between uploading case A and reviewing it, so NFR-08 exercises the Step 0 CSRF fix (#38) in a real, non-mocked browser, not just in Vitest. The test title is renamed to `"nfr08 uploads and analyses via the UI, approves all findings and drafts a letter, and is refused on own upload"` and SPEC §13's NFR-08 row is updated to match. `reviewerCtx` (a Playwright `APIRequestContext`) is kept only for the independent `freshTotals()` check that DECISIONS #34 relies on — that check must stay a separate, out-of-band verification, not something read back from the same browser session being tested.
**Date:** 2026-09-28

---

## Modernisation pass: portable LLM binary, golden set, CI, README

### 45. Claude CLI resolution order, resolved lazily
**Decision:** `app/llm.py` resolves the binary as `CLAUDE_BIN` (an empty value counts as unset), then `shutil.which("claude")`, then the old `~/.local/bin/claude.exe`, and raises `ClaudeBinaryNotFound` (a `RuntimeError` whose message names `CLAUDE_BIN`) when none is found. An explicit `CLAUDE_BIN` is returned as given and is not checked for existence, so pointing it at a missing path still fails at call time; NFR-08's setup relies on exactly that. Resolution happens on the first `complete()` call, not in the constructor: `call_llm` builds the default provider outside its retry/failure handling, so raising in the constructor would turn a missing binary into an uncaught crash and a `500`. Raised inside `complete()`, it follows the normal path (`ai_unavailable`, then `analysis_partial`, `503`, AI-06). `FakeProvider` and `call_llm` are unchanged.
**Date:** 2026-12-22

### 46. Golden labels are JSON, hand-derived and marked draft
**Decision:** YAML would need PyYAML, which is not in the NFR-01 stack, so the labels are `evals/golden/labels.json`, read with the built-in `json` module. Every label and bill carries `"status": "draft, needs author review"`. They were derived by reading the bills, the rate CSVs, the policy files and `app/rules.py`; the pipeline was not run to produce them, so a first real run may disagree and that disagreement is the review signal. The bills the labels depend on most (`golden_private_instruction_bill.json`) lean on BM25 ranking, which was reasoned about, not executed.
**Date:** 2026-12-22

### 47. What is scored, and how
**Decision:** A finding matches a label on (type, the bill's own `line_no`, `amount_paise`), the SPEC NFR-05 rule with `line_no` standing in for `bill_line_id`, which differs per database. All finding types except `not_checked` are scored (FR-15), so the 10 scored types are each labelled at least once. Keys are compared as a multiset. A bill "passes" only on an exact match (nothing missed, nothing extra). Recall and precision are pooled over all bills. Wilson 95% intervals are reported for the pass rate, recall and precision, but the NFR-05 bar (both at least 90%) is compared on the point estimates, as SPEC states it. The real-LLM runner writes `evals/results/golden_<UTC timestamp>.json` (types, line numbers, amounts and counts only, no environment values) and refuses `FakeProvider`. `docs/SPEC.md` was changed to say so (changelog 2026-12-22).
**Date:** 2026-12-22

### 48. Golden set size: 10 bills from 4
**Decision:** `samples/bills/` held 4 bills, not the 5 first assumed. Six `golden_*.json` bills were added to reach the 10 NFR-05 asks for, covering only existing finding types: rate above schedule (CGHS and PMJAY), a same-day duplicate next to a same-item-different-day non-duplicate, two package codes on one bill, an OT line with no code and no package, an injection phrase on an excluded item, and a bill with optional fields missing. `clean_bill.json` is the no-overcharge bill. "Wrong tax" and "missing fields" were not added as finding types because SPEC has none; "missing fields" is exercised as input shape only. The set has 20 labelled findings.
**Date:** 2026-12-22

### 49. Two small security fixes, the rest only listed
**Decision:** (a) `masking._bounded_literal_pattern` used `\b`, which fails when a known value starts or ends in a non-word character, so an address ending in `.` or `)` was never masked in pass 1 and never seen by the SEC-03 guard; it now uses `(?<!\w)…(?!\w)`, identical for word-edged values. (b) `extract_pdf` let any pypdf exception escape, so an unreadable PDF upload returned `500`; it now raises `ExtractionError("invalid_pdf")`, which the upload service already maps to `400`. Each has a test. Not changed, only reported: no request-size or PDF page limit on `POST /cases`, and no per-IP login limit (already documented under SEC-19).
**Date:** 2026-12-22

### 50. CI scope
**Decision:** `.github/workflows/ci.yml` runs on push to `main` or `master` and on pull requests: a backend job (Python 3.13, `pytest` with `-rs`, failing if the log contains "skipped") and a web job (Node 22, `npm ci`, `npm test`, `npm run build`). The Playwright e2e (NFR-08) is not run in CI because it needs a downloaded browser and a second server. CI uses the fake LLM only and no secrets; the session secret and API key in tests come from the test code itself.
**Date:** 2026-12-22
