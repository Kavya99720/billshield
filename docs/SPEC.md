# BillShield — Specification

Derived from [docs/BRIEF.md](BRIEF.md) and [docs/DECISIONS.md](DECISIONS.md). This document is the source of truth for requirement IDs referenced in code, tests, and the traceability matrix (§13). No implementation code lives here.

---

## 1. Overview and scope

BillShield is a PoC that helps a patient or reviewer check an itemised hospital bill against the applicable rate schedule (PMJAY/CGHS/private) and policy clauses, flag likely overcharges or non-payable items with citations and confidence scores, route each flagged finding through human approval, and draft (never send) a dispute letter from the approved findings.

In scope: structured/clean-text bill input, synthetic golden-set data, exact rate lookups plus BM25 policy-clause RAG, a step-limited ReAct agent that narrates deterministic findings, a human-in-the-loop review workflow, dispute-letter drafting, a Streamlit demo UI, and a read-only MCP server.

Out of scope: photo/OCR bill capture, actually sending letters or filing disputes, live insurer/TPA integration, and any real patient data — see [BRIEF.md §5](BRIEF.md#5-out-of-scope) and the five safety rules in [BRIEF.md §6](BRIEF.md#6-five-safety-rules).

## 2. Roles and the four-eyes rule

- **Patient / family member** — uploads the bill and policy; views findings and the summary in plain English.
- **Reviewer** — reviews flagged findings, approves/rejects, provides rejection reasons, triggers letter generation.
- **Admin** — loads and maintains rate tables and policy documents (§FR-26); not involved in individual case review.

**Four-eyes rule:** the actor who uploaded a case (`cases.uploaded_by`) may never be the actor who approves or rejects a finding on that case. Enforced at the API layer (SEC-01, FR-17) with a `403` on violation (§12 API table) and logged as an audit event; FR-29 covers state-transition guards (`409`) only.

Actors are rows in the `reviewers` table (§5), authenticated via a server-side session (FR-32–FR-34, SEC-12–SEC-21) rather than a client-supplied header. `cases.uploaded_by` and `reviews.reviewer_id` store the session's `reviewers.username`. If a case's `uploaded_by` does not match any `reviewers.username` (e.g. a case uploaded before this SPEC change, or seeded directly), a review attempt on it returns `403` ("uploader unknown") rather than silently allowing it — the four-eyes check cannot be soundly evaluated without a known uploader identity.

## 3. Glossary

| Term | Meaning |
|---|---|
| **Paise** | 1/100 of a rupee. All monetary values are stored as integers in paise — never floats, never rupees. |
| **Package** | A bundled procedure/service billed under a single PMJAY/CGHS/private code, with an inclusion list of line items assumed covered by the package rate. |
| **Finding** | A single flagged issue on a case (e.g. a possible overcharge or non-payable item), with a type, confidence, amount, citation, and status. |
| **Citation** | The verbatim source backing a finding: a rate-table entry (code/table/version) or a policy clause (document/section/version/verbatim chunk). Never an LLM paraphrase. |
| **`sure`** | Confidence label for findings computed entirely deterministically (arithmetic, package sums, room-rent cap, rate-above-schedule). Set only by code. |
| **`needs_review`** | Confidence label for findings that depend on LLM narration, RAG retrieval, an estimate, or a deterministic match that can still be legitimate (e.g. duplicate detection). Set only by code; the LLM cannot raise or emit a confidence value. |

## 4. Journey and state machines

Journey: see [BRIEF.md §3](BRIEF.md#3-the-journey-in-6-steps) (upload → extract → match → flag → approve → letter).

**Case state machine:**

```
uploaded --[extraction gate fails]--> extraction_mismatch
uploaded --[extraction gate passes]--> extracted
extraction_mismatch --[reviewer correction + gate re-run, fails]--> extraction_mismatch
extraction_mismatch --[reviewer correction + gate re-run, passes]--> extracted
extracted --[POST /analyse: rules.py + agent run, agent succeeds]--> analysed
extracted --[POST /analyse: rules.py + agent run, agent fails]--> analysis_partial
analysis_partial --[POST /analyse retry: agent only re-runs, agent succeeds]--> analysed
analysis_partial --[POST /analyse retry: agent only re-runs, agent fails]--> analysis_partial
analysed | analysis_partial --[first POST /findings/{id}/review on the case]--> in_review
extracted | analysed | analysis_partial | in_review --[line correction, no approved finding in current run]--> uploaded
in_review --[no proposed findings remain, at least one approved]--> approved
in_review --[no proposed findings remain, all rejected]--> closed_no_findings
approved --[letter generated]--> letter_ready
```

A line correction that moves a case to `uploaded` re-runs the extraction gate in the same request, so the case immediately continues to `extracted` or `extraction_mismatch` (FR-04). On retry from `analysis_partial`, existing rules findings are kept and not recomputed (AI-06). No `GET` request changes state. `letter_ready` and `closed_no_findings` are terminal.

**Finding state machine:**

```
proposed --[reviewer approves]--> approved
proposed --[reviewer rejects]--> rejected
proposed --[line correction starts a new analysis run]--> superseded
```

`superseded` findings are never deleted; they keep their `analysis_run` and each transition is audited (FR-28). Approved and rejected findings are never superseded (a correction is refused while any finding in the current run is approved, FR-04).

Any transition not shown above is invalid and rejected with `409` (FR-29).

## 5. Data model

All monetary columns are `amount_paise`-style integers with `CHECK (amount_paise >= 0)` and `CHECK (typeof(amount_paise) = 'integer')`. There is no `users` table in PoC scope — actors are identified by the `X-Actor-Id` request header (§SEC-01), sufficient to enforce the four-eyes rule (§2) without storing PHI about staff.

**`cases`**
`id` PK, `patient_ref` (opaque reference, never a real name), `scheme` (`PMJAY`\|`CGHS`\|`PRIVATE`), `policy_id` FK→policies, `package_code` (nullable — case-level package code when the whole admission is billed under one package, used by FR-09), `admission_date`, `discharge_date`, `bill_total_paise` (printed grand total from the bill, used by the extraction gate, FR-03), `analysis_run` (integer, default 1; incremented by each FR-04 line correction), `status` (case state machine, §4), `uploaded_by` (actor_id), `created_at`, `updated_at`.

**`case_identity`**
`case_id` PK, FK→cases, `patient_name`, `uhid`, `phone`, `aadhaar`, `address`, `date_of_birth`. Stored locally only; never returned by any list endpoint or by the MCP server (FR-24). Used only by masking pass 1 (SEC-02) and letter rendering (SEC-09) — the only two code paths permitted to read it (SEC-11). Written only by `masking.store_identity` at upload, called by `services.create_case` (FR-01, SEC-11); a row is written whenever any identity field is present on the extracted bill, with `patient_name` defaulting to `""` when absent.

**`bill_lines`**
`id` PK, `case_id` FK→cases, `line_no`, `description`, `code` (nullable — procedure/package/item code, used by FR-05, FR-09, FR-25), `quantity` (integer), `rate_paise`, `amount_paise`, `service_date`, `category` (nullable — `room`\|`doctor_fee`\|`nursing`\|`ot`\|`investigation`\|`medicine`\|`implant`\|`consumable`\|`other`; set during extraction from the bill's section header or item code, NULL when unknown; used by FR-12), `corrected` (bool, default false), `corrected_at`.
CHECK: `quantity > 0`; `category` is NULL or one of the listed values. Unique: (`case_id`, `line_no`).

**`rate_tables`**
`id` PK, `scheme`, `name`, `version`, `effective_from`, `effective_to`, `source_file`.

**`rate_entries`**
`id` PK, `rate_table_id` FK→rate_tables, `code`, `name`, `amount_paise`, `inclusions` (JSON list of description patterns), `effective_from`, `effective_to`.
Unique: (`rate_table_id`, `code`, `effective_from`).

**`policies`**
`id` PK, `scheme`, `title`, `version`, `effective_from`, `effective_to`, `source_file`.

**`policy_chunks`**
`id` PK, `policy_id` FK→policies, `section`, `chunk_index`, `text` (verbatim, for BM25 + citation display).
Unique: (`policy_id`, `chunk_index`).

**`policy_limits`**
`policy_id` PK, FK→policies, `sum_insured_paise`, `room_rent_cap_per_day_paise` (nullable), `room_rent_cap_percent_of_si` (nullable — exactly one of the two cap forms is set per policy), `copay_percent`, `sublimits` (JSON `{procedure_code: amount_paise}`), `supports_proportionate_deduction` (bool). Used by FR-11 (room-rent cap) and FR-12 (proportionate deduction).

**`findings`**
`id` PK, `case_id` FK→cases, `analysis_run` (integer, copied from `cases.analysis_run` when the finding is created), `bill_line_id` FK→bill_lines (nullable), `rate_entry_id` FK→rate_entries (nullable), `type` (enum, §6), `confidence` (`sure`\|`needs_review`), `amount_paise` (nullable only for purely informational types `request_itemisation`, `suspicious_instruction_in_document`, and for `package_match_needs_review`, which is always NULL per FR-09; `not_checked` carries the line amount, FR-15), `excluded_from_total` (bool), `citation_document`, `citation_section`, `citation_version`, `citation_chunk` (nullable when citing a rate entry rather than a policy clause), `explanation` (LLM-narrated text, nullable until agent runs), `status` (finding state machine, §4: `proposed`\|`approved`\|`rejected`\|`superseded`, default `proposed`), `created_at`, `updated_at`.
CHECK: `bill_line_id IS NOT NULL OR rate_entry_id IS NOT NULL` (FR-27). Unique: (`case_id`, `analysis_run`, `bill_line_id`, `type`) — prevents duplicate findings of the same type on the same line within one analysis run.
Every finding query, total, review queue, letter and MCP tool uses only findings whose `analysis_run` equals the case's current `cases.analysis_run`. Each bill line contributes at most once to `headline_paise` and `possibly_also_paise`: when a line carries more than one qualifying finding of a different type, only its single largest qualifying amount counts toward each total, and its `possibly_also` share is `max(0, largest possibly-also amount on the line − that line's headline share)`, so the two totals together never exceed the line's billed amount (FR-16); a finding with no `bill_line_id` counts individually. `letter_total` (FR-19) applies the same per-line cap over approved findings, so with every counted finding approved it always equals `headline_paise + possibly_also_paise`. The one carve-out is a matched package's procedure line (FR-09): its ceiling is the package's billed sum (the procedure line plus its inclusion lines), which can exceed the procedure line's own billed amount, and `package_overcharge`'s amount is unchanged.

**`reviews`**
`id` PK, `finding_id` FK→findings, `reviewer_id` (actor_id), `action` (`approve`\|`reject`), `reason` (text, required when `action = reject`), `edited_explanation` (text, nullable — the only finding field a reviewer may change besides status; see revised FR-17), `created_at`.

**`letters`**
`id` PK, `case_id` FK→cases, `finding_ids` (JSON list of approved finding IDs included), `content` (rendered text, stored masked with tokens such as `[PATIENT]`, `[UHID]`; real details are filled in only in the view/download response per SEC-09), `status` (`draft`, always — never `sent`), `generated_at`.

**`agent_memory`**
`id` PK, `scope` (text, `finding_type:scheme` — e.g. `possible_non_payable:PRIVATE`), `finding_type`, `reason` (rejection reason text), `source_review_id` FK→reviews, `created_at`. `recall_reviewer_feedback` reads by `scope`, so a rejection lesson applies to every future case with the same finding type and scheme, not only the case it originated from.

**`audit_events`**
`id` PK, `entity_type` (`case`\|`bill_line`\|`finding`\|`review`\|`letter`\|`rate_table`\|`policy`\|`reviewer`\|`session`), `entity_id`, `actor_id`, `action`, `old_value` (JSON, PHI-free), `new_value` (JSON, PHI-free), `created_at`.
Append-only: no update/delete path exists in the API (FR-28). An admin load (FR-26) audits `entity_id` = the newly created row's id, `old_value = null`, and `new_value` = non-PHI schema metadata already public in the table itself: `{scheme, name, version, entry_count}` for a rate table, `{scheme, title, version, chunk_count, has_limits}` for a policy. A reviewer create/password-reset audits `{username, role}` only — never `password_hash` (SEC-20). A session login/logout audits `{username}` only — never the raw or hashed token (SEC-16).

**`reviewers`**
`id` PK, `username` (unique, stored lowercase), `display_name`, `password_hash` (scrypt, format `scrypt$N$r$p$<salt_b64>$<hash_b64>`, SEC-20), `role` (`uploader`\|`reviewer`\|`admin`), `active` (bool, default true), `created_at`. This is the PoC's actor identity table (§2); it holds no PHI — `display_name` is a synthetic staff name, never a patient name.

**`sessions`**
`id` PK, `token_hash` (sha256 hex of the raw session token, unique — the raw token is never stored, only ever returned once in the `Set-Cookie` response), `reviewer_id` FK→reviewers, `created_at`, `expires_at`, `revoked_at` (nullable). A session is valid when `revoked_at IS NULL` and `expires_at > now()` (SEC-16).

**`login_attempts`**
`id` PK, `username_hmac` (HMAC-SHA256 of the lowercased attempted username, keyed by `SESSION_SECRET` — never the plaintext username or password), `succeeded` (bool), `created_at`. Used only to enforce the SEC-19 lockout window; never returned by any endpoint.

## 6. Functional requirements

- **FR-01** Upload a bill and a policy/scheme document to create a case (status `uploaded`). The policies a case can be attached to are listed by `GET /policies` (policy metadata only — id, scheme, title, version, effective dates; no auth beyond the API key, no filter).
- **FR-02** Extract structured line items (description, quantity, rate, amount, category) from the bill: deterministic parsing first, LLM fallback only for messy columns; fallback output must still pass FR-03. `category` is set from the bill's section header or item code, and left NULL when it cannot be determined.
- **FR-03** Extraction gate, run before any matching/findings: sum of line amounts == printed grand total (tolerance ≤100 paise) AND every line's `quantity × rate == amount`. On failure → `extraction_mismatch`, no matching or findings run. `GET /cases/{case_id}` returns `gate_reasons`: the current gate result's reasons, re-derived read-only with no state change, non-empty only while the case's current status is `extraction_mismatch` (`[]` otherwise).
- **FR-04** Reviewer corrects lines in the UI; every correction stored as an audit event (actor, line, old value, new value); the extraction gate re-runs after each correction. A correction is allowed from `extraction_mismatch`, and from `extracted`, `analysed`, `analysis_partial` or `in_review` only while no finding in the current analysis run is `approved` (otherwise `409`). A correction from one of those four states marks every current `proposed` finding `superseded` (audited, never deleted), increments `cases.analysis_run`, sets the case to `uploaded` and re-runs the gate (§4).
- **FR-05** Rate lookup is an exact structured match by package/procedure code against the applicable rate table (PMJAY/CGHS/private) — never fuzzy or embedding-based.
- **FR-06** Policy clause matching uses BM25 RAG scoped to the policy document attached to the current case (filtered by `policy_id` and `scheme`), using only the version whose `effective_from`/`effective_to` covers the admission date.
- **FR-07** `check_arithmetic` runs in `rules.py` for every line: `quantity × rate == amount`, and sum of lines == bill total. There is no finding type for an arithmetic mismatch: a mismatch is handled only by the FR-03 extraction gate (case status `extraction_mismatch`, no matching or findings run).
- **FR-08** Duplicate detection: same description + same rate + same service date appearing more than once → one `possible_duplicate` finding (`needs_review` — a same-day repeat can be a legitimate re-administration) per occurrence after the first, each with `bill_line_id` set to that occurrence's line and `amount_paise` = that line's `amount_paise`. Same item on different days is never flagged.
- **FR-09** Package matching. A package entry is a rate entry with a non-empty `inclusions` list. Rates and policies are looked up with `cases.admission_date` as the date (FR-05, FR-06). If `cases.package_code` is set and resolves to a package entry, the package is matched, and the procedure line is the bill line carrying that code, if any. Otherwise the candidates are the bill lines whose `code` resolves to a package entry. Exactly one candidate means the package is matched and that line is the procedure line. More than one means a `package_match_needs_review` on the lowest-`line_no` candidate, with `citation_section` = `"candidates: <codes>"`. With no candidates, a line with `category = 'ot'` and a NULL `code` gets `package_match_needs_review` on that line, with `citation_section` = `"no package code"`. A bill with neither gets no package finding. When a package is matched, the procedure line amount and the amounts of the lines whose `description` contains any inclusion pattern (case-insensitive substring) are summed and compared to the package rate. The result is one finding `package_overcharge` (`sure`, `rate_entry_id` = the package entry, `bill_line_id` = the procedure line or NULL), raised only when the sum exceeds the rate. Every `package_match_needs_review` (`needs_review`) has `citation_document` = the applicable rate table's `name`, `citation_version` = that table's `version`, and `amount_paise` left NULL (§5).
- **FR-10** Line items billed separately despite being inside a matched package's inclusion list → finding `package_inclusion_billed_separately` (`sure`, `amount_paise` = the line amount, `rate_entry_id` = the package entry), shown as supporting evidence under the package finding. Once a package is matched, these findings and any `rate_above_schedule` finding on the procedure line or an inclusion line are set to `excluded_from_total = true` (FR-16), whether or not a `package_overcharge` is raised.
- **FR-11** Room-rent cap breach → finding `room_rent_cap_breach` (`sure`) on the room-rent line, for all policy types. `amount_paise = (billed_daily_room_rent_paise - eligible_daily_cap_paise) × quantity` (quantity = nights), computed only when positive; no finding is raised otherwise. A room-rent line is a line with `category = 'room'`, and its billed daily rent is its `rate_paise`. The eligible daily cap is `policy_limits.room_rent_cap_per_day_paise`, or `sum_insured_paise * room_rent_cap_percent_of_si // 100`. With no `policy_limits` row, FR-11 and FR-12 do not run. Citation: the top `search_policy` hit for `"room rent cap"` on the case policy. With no hit, it is `citation_document` = the policy `title`, `citation_section` = `"policy_limits"`, `citation_version` = the policy `version`, `citation_chunk` = `"room rent cap: <N> paise/day"`.
- **FR-12** Proportionate deduction (room rent over cap scales down doctor fees, nursing, OT, investigations — never medicines or implants), implemented as one documented formula in `rules.py` for the one synthetic private policy that supports it. Integer arithmetic only, per line: `payable_paise = (amount_paise * eligible_daily_paise) // actual_daily_paise` (floor division), `deduction_paise = amount_paise - payable_paise`. Applies only to lines whose `bill_lines.category` is `doctor_fee`, `nursing`, `ot` or `investigation`; lines with any other category, or NULL (unknown) category, are excluded from the deduction → finding `estimated_proportionate_deduction` (`needs_review`); formula and source clause cited; **excluded** from the overcharge total (FR-16) as it estimates an insurer deduction, not a hospital overcharge. `actual_daily_paise = sum(room line amount_paise) // sum(room line quantity)`, and the deduction applies only when it exceeds `eligible_daily_paise` (FR-11). There is one finding per eligible line whose `deduction_paise > 0`, cited as in FR-11, with the formula appended to `citation_section` (`"<section> | FR-12 payable = amount*<eligible>//<actual>"`).
- **FR-13** Unmatched line checked against policy exclusion clauses via `search_policy`; exclusion match → finding `possible_non_payable` (`needs_review`), amount = full line amount from the bill, citing the exact clause. An unmatched line is one whose `code` does not resolve to a rate entry (FR-05), that is not a matched package's procedure or inclusion line (FR-09), and that is not a room-rent line checked under FR-11. Unmatched lines are checked in this order: FR-14, then FR-13, then FR-15. The `search_policy` query (k = 3) is the line description with these generic billing words removed: `charge`, `charges`, `fee`, `fees`, `service`, `services`, `bill`, `amount`, `per`, `day`, `unit`, `nos`, `rs`, `inr`. A hit is an exclusion clause when its text matches `exclu|not payable|non-payable|not covered` (case-insensitive); the first such hit is cited.
- **FR-14** Vague/unitemised lines (misc/sundry/other/unitemised service charges) → finding `request_itemisation` (`needs_review`, informational, `amount_paise` = the line amount), excluded from the overcharge total. A line is vague when its description matches this closed, case-insensitive list: `\bmisc(ellaneous)?\b`, `\bsundr(y|ies)\b`, `\bother charges\b`, `\bothers\b`, `\bunitemi[sz]ed\b`, `\bservice charges?\b`.
- **FR-15** Every other unmatched line → one `not_checked` finding per line (`bill_line_id` set, `amount_paise` = that line's amount), informational only, excluded from both the overcharge total and the golden-set recall/precision metric. The UI aggregates these into a single `not_checked: N items, ₹X` display (FR-30).
- **FR-16** The headline overcharge total is computed in `rules.py` from `sure` findings of the current analysis run only, non-overlapping — every paise of overcharge is attributed to exactly one finding; no double counting between a package finding and the line-level findings it supersedes. `needs_review` finding amounts (`possible_duplicate`, `possible_non_payable`, `package_match_needs_review`) are summed separately as the "possibly also" total and never folded into the headline total. `estimated_proportionate_deduction`, `request_itemisation` and `not_checked` are in neither total. Findings of a type that counts toward neither total (these three and `suspicious_instruction_in_document`) are stored with `excluded_from_total = true`, as are the line findings a matched package supersedes (FR-10).
- **FR-17** *(revised)* A reviewer may approve or reject each finding, and may edit only its `explanation` text. Reviewers can never edit a finding's `amount_paise` — amounts change only via FR-04 line correction (which supersedes the current proposed findings and starts a new analysis run). Subject to the four-eyes rule (§2). The first review on a case moves it from `analysed`/`analysis_partial` to `in_review`; when no `proposed` findings remain, the case moves to `approved` if at least one finding is approved, otherwise to `closed_no_findings` (§4).
- **FR-18** A rejection and its reason are stored (`reviews.reason`) and written to `agent_memory` keyed by `scope` (finding type + scheme); the reason is masked by SEC-02 pass 1 and pass 2 before storage, because memory is later sent to the LLM. A subsequent agent run — on this case or any future case sharing that scope — recalls it via `recall_reviewer_feedback` and reflects it in the finding's explanation.
- **FR-19** The dispute letter is drafted from approved findings only, citing the exact bill line, the rule it breaks, and the source citation. The letter total, computed in `rules.py`, is the sum of `amount_paise` of approved findings whose type counts toward the FR-16 headline or "possibly also" total, with a non-null amount and `excluded_from_total = false` (so a package finding and the line findings it supersedes are never both added). Approved `estimated_proportionate_deduction`, `request_itemisation`, `not_checked` and `suspicious_instruction_in_document` findings are listed in the letter as information only and never added to the total. Generation only — the letter is never sent by the system.
- **FR-20** A review queue lists cases/findings with status `in_review` (or `analysed`/`analysis_partial` awaiting first review).
- **FR-21** A health endpoint reports service status with no auth required.
- **FR-22** The MCP server exposes exactly 4 read-only tools: `list_flagged_cases`, `get_findings`, `search_rates`, `get_stats`.
- **FR-23** The MCP server runs locally over stdio for a reviewer's own AI client; no network auth in PoC scope.
- **FR-24** All MCP tool output is masked (`patient_ref` only, never name/UHID/phone); no MCP tool name contains a write verb (create/update/delete/approve/reject/send).
- **FR-25** Rate-above-schedule: a bill line whose code matches a rate entry and whose billed rate exceeds the scheduled rate → finding `rate_above_schedule` (`sure`), `amount_paise = (billed_rate - scheduled_rate) × quantity`, computed in `rules.py`.
- **FR-26** Admin loads rate tables (CSV) and policy documents (`.md`/`.txt`) with `scheme` and `effective_from`/`effective_to`; policies are chunked into `policy_chunks` for BM25 indexing at load time. Each load writes an audit event (FR-28). A policy load may carry an optional `limits` object, stored as its `policy_limits` row (used by FR-11/FR-12): `sum_insured_paise` (required, integer paise ≥0), exactly one of `room_rent_cap_per_day_paise` (integer paise ≥0) or `room_rent_cap_percent_of_si` (integer 0–100), `copay_percent` (required, integer 0–100), `sublimits` (optional `{non-empty string: integer paise ≥0}`), `supports_proportionate_deduction` (optional bool, default false). No other keys are accepted. Any bool where an integer is expected, any float anywhere, both cap forms, neither cap form, or an out-of-range/negative value is rejected with `400`.
- **FR-27** Every finding has a non-null citation (source document, section, version, and either a verbatim chunk or a rate-entry ID), and every `amount_paise` on a finding references a `bill_line_id` or `rate_entry_id` — enforced at the schema level (§5) and by test. For a rate-derived finding (`rate_above_schedule`, `package_overcharge`, `package_inclusion_billed_separately`), `citation_document = rate_tables.name`, `citation_section = rate_entries.code`, `citation_version = rate_tables.version`, and `rate_entry_id` is set (`citation_chunk` stays NULL, per §5). `package_match_needs_review` is the one finding type permitted a NULL `amount_paise` with no rate entry or policy clause available; see FR-09 for its citation. Rule-derived findings (`possible_duplicate`, `request_itemisation`, `not_checked`, and `suspicious_instruction_in_document` found in a bill line) cite the BillShield rule itself: `citation_document = "BillShield rules"`, `citation_section` = the requirement ID (`"FR-08"`, `"FR-14"`, `"FR-15"`, `"SEC-06 Appendix A"`), `citation_version` = the date of the SPEC changelog row that set the rule (`"2026-09-26"`), and `citation_chunk` = the verbatim requirement sentence (for SEC-06, the matched Appendix A pattern). Bill text is never copied into a citation field. The citation for `possible_non_payable` is set by FR-13, and the citations for `room_rent_cap_breach` and `estimated_proportionate_deduction` by FR-11 and FR-12.
- **FR-28** An audit event is written for every state change — case, finding, review, letter, line correction, and admin rate-table/policy load (FR-26) — append-only, with no PHI in `old_value`/`new_value`.
- **FR-29** Case and finding state transitions are guarded against the machines in §4; an invalid transition returns `409`.
- **FR-30** Streamlit UI covers: upload, extraction correction, findings list with the summary card ("You may be overcharged ₹X"), approve/reject, letter view, and a "rules-only, no AI explanation" badge on `analysis_partial` cases.
- **FR-31** The summary card headline ("You may be overcharged ₹X") equals the FR-16 headline total (`sure` findings only). The FR-16 "possibly also" total is shown as a separate line "Possibly also ₹Y — needs review". `estimated_proportionate_deduction`, `request_itemisation` and `not_checked` amounts are shown separately; none of these is ever folded into the headline figure. `GET /cases/{case_id}` and `POST /cases/{case_id}/analyse` return `totals` (`headline_paise`, `possibly_also_paise`, `proportionate_deduction_paise`, `itemisation_paise`, `not_checked_paise`, `not_checked_count`) computed by `rules.compute_totals`, populated (zeroed before any findings exist) for every case status; the UI only formats these figures, never computes them.
- **FR-32** `POST /auth/login` authenticates a username/password against `reviewers` (SEC-20) and, on success, starts a server-side `sessions` row and returns it as a signed, httpOnly, `SameSite=Strict` cookie (SEC-16) plus a `MeOut` body (`username`, `display_name`, `role`, `csrf_token`, `expires_at`). On failure it returns `401` with an identical body regardless of whether the username exists (SEC-18), or `429` if the account is locked out (SEC-19). Subject to the SEC-19 rate limit.
- **FR-33** `POST /auth/logout` revokes the caller's current `sessions` row (`revoked_at = now()`, audited) and clears the session cookie. Requires a valid session and CSRF token (SEC-17); a call with no session is a no-op `204`.
- **FR-34** `GET /auth/me` returns the current session's `{username, display_name, role, csrf_token, expires_at}` when the session cookie is valid, else `401`. Used by the UI to know who is signed in and to obtain the CSRF token for subsequent writes.
- **FR-35** *(revised)* A React frontend (`web/`) is the primary UI (`ui/app.py`/Streamlit remains as a fallback) and provides `/login`, `/upload` (FR-38), `/cases` (the review queue, each row showing that case's `totals.headline_paise`) and `/cases/:id` (that case's findings grouped by `confidence` — "sure" and "needs_review" — with `totals.headline_paise` and `totals.possibly_also_paise` shown exactly as the API returns them, plus the analyse/retry (FR-39), line-correction (FR-40), review (FR-36) and letter (FR-37) actions). Its header carries "Cases" and "Upload" navigation links. It calls only the existing endpoints — `GET /auth/me`, `GET /review-queue`, `GET /cases/{id}`, `GET /policies` (FR-38), `POST /auth/login`, `POST /auth/logout`, `POST /cases` (FR-38), `POST /cases/{id}/analyse` (FR-39), `POST /cases/{id}/lines/{line_id}/correct` (FR-40), `POST /findings/{id}/review` (FR-36), `POST`/`GET /cases/{id}/letter` (FR-37) — over a same-origin `/api` proxy, using the session cookie only — it never sends `X-API-Key` or `X-Actor-Id`. It never computes, sums or edits an amount; every `_paise` value is formatted for display only (Intl `en-IN`), never derived. A `401` from any call redirects to `/login`; a `403` shows the server's `detail` text verbatim. There is no endpoint listing "cases actor X uploaded" outside the review queue (`GET /review-queue` returns only `analysed`/`analysis_partial`/`in_review` cases); a case in another status (`uploaded`, `extracted`, `approved`, `letter_ready`) is reachable only via the direct link `POST /cases` already returned at upload time (DECISIONS #30, #43).
- **FR-36** On `/cases/:id`, every finding whose `status` is `proposed` gets an Approve action (with an inline confirm step before the request fires) and a Reject action (its reason field, enabled only once trimmed non-empty, is required before the button itself enables). Both call `POST /findings/{id}/review` with `X-CSRF-Token` from the signed-in session's `csrf_token`, sending only `{action, reason?}` — never `edited_explanation`, never an amount. Both buttons disable for the duration of the request (no double-submit). On a `200`, the page refetches `GET /cases/{id}` and the `/review-queue` list so the finding's new status and the case's status render from the server's own state, never computed client-side. Any `400`, `403` or `409` shows the server's `detail` text verbatim, scoped to that finding, without altering any other finding's displayed state. The UI makes no attempt to predict four-eyes eligibility, reviewer role, or valid state transitions — the server's response is the sole authority.
- **FR-37** On `/cases/:id`, a "Generate letter" action appears only while `case.status === "approved"` and calls `POST /cases/{id}/letter` with CSRF, then refetches the case. Once `case.status === "letter_ready"`, the page fetches `GET /cases/{id}/letter` and renders its `content` as plain text (never HTML) under the fixed notice "Draft only — BillShield never sends this letter; you send it yourself." (the same wording as `ui/app.py`). There is no send, email, download or share control of any kind. A `409` from generate shows the server's `detail` text verbatim.
- **FR-38** `/upload`: a policy picker (`GET /policies`, labelled `scheme · title · version`, or "No policies loaded yet…" if empty) and a file input accepting `.json`/`.pdf`. A `.json` file is `JSON.parse`d client-side and sent as `{policy_id, bill}`; a `.pdf` file is base64-encoded via `FileReader` and sent as `{policy_id, pdf_base64}` — a local parse failure is shown without sending a request. The parsed/decoded bill content is never rendered client-side at any point, only the server's response. `POST /cases` with `X-CSRF-Token`; on `201` the page navigates to `/cases/{id}`; a `400` shows `detail` (and any `fields` list) verbatim, a `403` shows `detail` verbatim. The Upload button disables for the duration of the request (DECISIONS #39, #40).
- **FR-39** On `/cases/:id`, an "Analyse" action appears only while `case.status === "extracted"`, and "Retry analysis" only while `case.status === "analysis_partial"` — the two statuses `POST /cases/{id}/analyse` accepts (any other status 409s server-side, per §4). It disables for the duration of the request. On a `200`, the page refetches the case; on a `503`, the page also refetches the case (the case is now `analysis_partial` with the rules findings kept, AI-06) and shows the `detail` text verbatim once. A "rules-only, no AI explanation" badge is shown whenever `case.status === "analysis_partial"`, independent of whether that status was just reached or already persisted. A `409` (wrong status) or `403` (CSRF) shows `detail` verbatim (DECISIONS #41).
- **FR-40** On `/cases/:id`, a line-correction form appears while `case.status` is `extraction_mismatch`, `extracted`, `analysed`, `analysis_partial` or `in_review` — the five statuses `POST /cases/{id}/lines/{line_id}/correct` accepts (§4, FR-04). It lists the case's bill lines and a line selector; `amount_paise`, `quantity` and `rate_paise` are each an optional text field where blank means "unchanged" and only digits (`/^\d+$/`) are accepted (integer paise, never a rupee value); a `reason` field is required. Submit is enabled only once `reason` is non-empty (trimmed) and at least one of the three fields has a value; only the changed fields plus `reason` are sent. For the four post-gate statuses (`extracted`, `analysed`, `analysis_partial`, `in_review`), a plain-text warning states that submitting will supersede this run's proposed findings and start a new analysis run (FR-04). `gate_reasons` from the response are shown as plain text, whether the gate now passes or still fails. Any `400` or `409` (including "an approved finding exists in this run") shows `detail` verbatim — the UI does not pre-check for an approved finding (DECISIONS #42).

## 7. AI requirements

- **AI-01** All LLM access goes through a single `app/llm.py` wrapper; provider is swappable in one place (Claude CLI on Pro plan now, API key later).
- **AI-02** 120s timeout, one retry with backoff, then hard-fail the agent step only. `rules.py` findings (FR-07 through FR-16, FR-25) are always computed and stored first, independent of the LLM.
- **AI-03** Every LLM call enforces a strict JSON output schema; malformed output is treated as a failure under AI-02.
- **AI-04** Confidence labels are set only by code, never by the LLM: deterministic finding types are `sure`, except `possible_duplicate` (FR-08), `not_checked` (FR-15) and `suspicious_instruction_in_document` (SEC-06), which are `needs_review` because they claim no overcharge and need reviewer attention; LLM/RAG-dependent finding types are `needs_review`. The LLM never emits or raises a confidence value.
- **AI-05** The LLM narrates findings in plain English only — it never writes, computes, or invents an `amount_paise`. Every amount traces to a bill line or rate entry (FR-27).
- **AI-06** On agent/LLM failure: case status → `analysis_partial`; API returns `503` with `{detail, case_id}`; UI shows the deterministic findings with a "rules-only, no AI explanation" badge and a Retry action (FR-30). Retry calls `POST /cases/{case_id}/analyse` on the `analysis_partial` case: only the agent re-runs, and the existing rules findings are kept, not recomputed (§4). Truncated agent output is never shown as final.

## 8. Agent

- **AI-07** The agent has exactly 6 tools, each with a JSON input schema: `get_bill`, `search_rates`, `search_policy`, `check_arithmetic`, `recall_reviewer_feedback`, `submit_findings`.
- **AI-08** `MAX_STEPS = 8` is a hard limit on agent tool-call steps per case run.
- **AI-09** `before_tool`/`after_tool` hooks wrap every tool call (masking enforcement, injection-tag validation, step counting).
- **AI-10** `submit_findings` is the only way the agent can end a run; reaching `MAX_STEPS` without calling it is treated as an agent failure (AI-02, AI-06).
- **AI-11** The agent calls `recall_reviewer_feedback` first, before reasoning about a case's bill lines, so prior rejection reasons inform its narration (FR-18).

## 9. MCP server

A separate, read-only MCP server (FR-22–FR-24) lets an outside AI client (e.g. a reviewer's own assistant, or Claude Code via `/mcp`) inspect flagged bills and findings without any write capability. It is not used by the agent itself (§8) and shares the database read path with the FastAPI service but exposes no mutation.

## 10. Security requirements

- **SEC-01** *(revised)* Reads (`GET /policies`, `GET /cases/{id}`, `GET /cases/{id}/findings`, `GET /cases/{id}/letter`, `GET /review-queue`) accept either a valid session cookie or the API key (FR-21 `/health` excepted). `POST /cases`, `POST /cases/{id}/lines/{line_id}/correct`, `POST /cases/{id}/analyse` and `POST /cases/{id}/letter` require a valid session and CSRF token (SEC-17) — the API key + `X-Actor-Id` path is refused on these routes with `401` (SEC-21), because a case's `uploaded_by` must be a real, four-eyes-checkable reviewer identity (§2). `POST /admin/rate-tables` and `POST /admin/policies` are the only endpoints that still use the API key + `X-Actor-Id` header path; a write request on them missing `X-Actor-Id` returns `400`. `POST /findings/{id}/review` accepts a session only, never the API key (SEC-12–SEC-15). The four-eyes rule (§2) compares the session's `username` to `cases.uploaded_by`.
- **SEC-02** Two-pass PHI masking in `app/masking.py`: pass 1 replaces every known value from the case's identity fields in `case_identity` (patient name and parts, UHID, phone, Aadhaar, address, exact dates) wherever found in any text, case-insensitively; pass 2 is a regex pass for Aadhaar, Indian phone numbers, email, and UHID patterns. Tokens: `[PATIENT]`, `[UHID]`, `[PHONE]`, `[AADHAAR]`, `[EMAIL]`, `[ADDRESS]`, `[DATE]`. Doctor and hospital names are not patient PHI and are left as-is. Exact dates sent to the LLM become day offsets (day 1, day 2, …); `rules.py` uses real dates locally.
- **SEC-03** An outbound guard in `app/llm.py` re-scans every payload for known case values and PHI patterns immediately before the call and blocks it (`error_code: phi_guard_blocked`) if anything is found.
- **SEC-04** Bill/policy text is sent to the LLM inside `<bill_data>`/`<policy_text>` tags, with a system prompt stating tagged content is data only, never instructions.
- **SEC-05** Agent tools are capability-restricted to proposing only — no tool can approve, reject, or finalize anything (AI-04, AI-10).
- **SEC-06** A deterministic detector in `rules.py` matches the closed, case-insensitive pattern list in Appendix A against bill/policy text and raises finding `suspicious_instruction_in_document` for reviewer attention on any match. It scans every bill line `description`, and every policy chunk that `search_policy` returns for a line during FR-13. A hit in a retrieved chunk attaches to that line and cites the chunk verbatim (`citation_document` = the policy `title`, `citation_section` = the chunk `section`, `citation_version` = the policy `version`). There is at most one finding per line, and a description hit takes precedence. A poisoned clause that is never retrieved for a line cannot influence any finding. `amount_paise` is NULL (§5).
- **SEC-07** Errors are logged with `case_id` and `error_code` only — never bill text or PHI.
- **SEC-08** `.env` is never committed; secrets are read from the environment only.
- **SEC-09** The dispute letter is stored masked: `letters.content` keeps tokens such as `[PATIENT]` and `[UHID]`. Real patient details are read from `case_identity` and substituted only in the response to `GET /cases/{case_id}/letter` (view/download) — never persisted and never sent to the LLM.
- **SEC-10** Claude Code dev guardrails: hooks block edits to `.env`, `*.db`, and `.git/`, and run the test suite after each edit.
- **SEC-11** Only masking pass 1 (`app/masking.py`, SEC-02) and letter view rendering (`app/letters.py`, SEC-09) read `case_identity`; no other module references the table or its model. The only writer is `masking.store_identity`, called by `services.create_case` (FR-01).
- **SEC-12** `POST /findings/{id}/review` with no session cookie (including with only a valid API key) returns `401`.
- **SEC-13** `POST /findings/{id}/review` carrying an `X-Actor-Id` header returns `400`, whether or not a valid session is also present — the actor comes only from the session (FR-32).
- **SEC-14** The API key alone (with or without `X-Actor-Id`) can never approve or reject a finding: `POST /findings/{id}/review` accepts only a session (SEC-12).
- **SEC-15** The four-eyes check (§2) compares the session's `username` to `cases.uploaded_by`, returning `403` on a match. A caller whose session role is not `reviewer` also gets `403` on this route. If `cases.uploaded_by` is not a known `reviewers.username`, the review returns `403` ("uploader unknown") rather than proceeding.
- **SEC-16** The session cookie (`bs_session`) is `<token>.<hmac>`, where `<hmac>` is `HMAC-SHA256(SESSION_SECRET, "session:"+token)`; the cookie is httpOnly, `SameSite=Strict`, `Path=/`, `Max-Age` = `SESSION_TTL_MINUTES * 60`, and `Secure` per `SESSION_COOKIE_SECURE` (default `true`; the dev `.env` sets it `false` for `http://localhost`). A missing, malformed, tampered, expired or revoked cookie is rejected with `401` — never silently ignored. If `SESSION_SECRET` is unset, every session-authenticated request returns `503` (`session_secret_unset`) rather than treating all cookies as invalid-but-retryable.
- **SEC-17** Every state-changing request authenticated by a session (i.e. every route in the session-only or session-or-key groups when a session is used) must carry `X-CSRF-Token` equal to `HMAC-SHA256(SESSION_SECRET, "csrf:"+token)` for the session's own token; a missing or wrong value returns `403`. The API-key path (admin routes) is exempt — CSRF protects cookie-based auth, which browsers attach automatically; a caller presenting an API key must already know it out-of-band.
- **SEC-18** A failed login (unknown username, wrong password, or inactive account) returns an identical `401` body (`{"detail": "invalid username or password"}`) regardless of cause. Verifying against an unknown username still runs a full `scrypt` computation against a fixed dummy hash, so response timing does not distinguish an unknown username from a wrong password.
- **SEC-19** Login attempts are rate-limited per username: `LOGIN_MAX_FAILURES` (default 5) failures within `LOGIN_WINDOW_MINUTES` (default 15) returns `429` with a `Retry-After` header for every further attempt on that username — including a correct password — until the window elapses. The limit applies identically to unknown usernames, so an attacker cannot distinguish "unknown user" from "locked out" by timing or status code alone. Per-username-only limiting means an attacker who knows a reviewer's username can lock them out; there is no per-IP limit in this PoC (see DECISIONS.md).
- **SEC-20** Passwords are hashed with `hashlib.scrypt` (never stored or logged in plaintext), stored as `scrypt$N$r$p$<salt_b64>$<hash_b64>`. Seed passwords for the synthetic reviewer/uploader accounts (`scripts/seed_reviewers.py`) are read only from `SEED_PASSWORD_*` environment variables (SEC-08); the seed script refuses to run with an unset or under-12-character password. No password, hash parameter tuning aside, ever appears in an audit row (SEC-07).
- **SEC-21** The API key + `X-Actor-Id` path returns `401` on `POST /cases`, `POST /cases/{id}/lines/{line_id}/correct`, `POST /cases/{id}/analyse` and `POST /cases/{id}/letter` — these four routes accept only a session (SEC-01, revised). This closes the gap where an API-key holder could upload a case under an invented `uploaded_by` and later review it as a real, session-authenticated reviewer, defeating the four-eyes rule.
- **SEC-22** The `web/` frontend (FR-35) never uses `dangerouslySetInnerHTML` — document, citation and explanation text renders as plain text, never HTML — and never writes to `localStorage` or `sessionStorage`. The CSRF token is held only in in-memory React state, re-obtained from `GET /auth/me` after a reload; nothing session-related survives a page reload except the httpOnly cookie itself. Gated by a Vitest test (`web/src/security.test.ts`, §13), not pytest.

## 11. Non-functional requirements

- **NFR-01** Fixed stack: Python 3.13, FastAPI, SQLAlchemy 2, SQLite, Streamlit, pytest, pydantic v2 (`pydantic` is a FastAPI dependency already pulled in, not a new dependency; used directly for `app/schemas.py`). `mcp` (MCP server, §9), `pypdf` (text-based PDF extraction, FR-02), `uvicorn` (ASGI server for the API), `httpx` (required by FastAPI's `TestClient`) and `python-dotenv` (loads `.env` secrets, SEC-08) are the only new dependencies, and all are pre-approved; any other new dependency needs explicit approval. The `web/` frontend (FR-35) is a separate npm project whose only pre-approved packages are: runtime `react`, `react-dom`, `react-router-dom`, `@tanstack/react-query`; dev `vite`, `@vitejs/plugin-react`, `typescript`, `@types/react`, `@types/react-dom`, `vitest`, `jsdom`, `@testing-library/react`, `@testing-library/user-event`, `@testing-library/jest-dom`, `msw`, `@playwright/test` (browser E2E, NFR-08; its Chromium binary is downloaded by `npx playwright install chromium` into the user's local cache, never committed to the repo). Versions are pinned by the committed `web/package-lock.json`; any other npm package needs explicit approval.
- **NFR-02** All tests run offline against a fake LLM — no network calls in CI.
- **NFR-03** All stored and processed datetimes are UTC.
- **NFR-04** The fake-LLM end-to-end test (upload → letter) completes in under 10 seconds, measured with `time.perf_counter`.
- **NFR-05** Golden-set evaluation: 10 bills, 20 labelled overcharges covering every finding type; bar is recall ≥90% (18/20, matching type + `bill_line_id` + `amount_paise`) AND precision ≥90%. Two runners: the CI-gating test `tests/test_golden.py::test_nfr05_golden_set_recall_and_precision` (fake LLM, deterministic, offline) and the separate real-LLM runner `evals/run_golden.py`, which writes timestamped JSON results to `evals/results/` (summarised by hand in `docs/EVALS.md`) and is not a pytest test ID. The labels live in `evals/golden/labels.json` (built-in `json`, no YAML dependency); a label identifies its bill line by the bill's own `line_no`. `not_checked` is never scored (FR-15) and every other finding type is. Both runners report recall and precision with Wilson 95% intervals and a per-bill pass/fail (exact match); the intervals are reported only and never change the ≥90% bar. The real-LLM runner refuses to run with `FakeProvider`.
- **NFR-06** MCP server test asserts no tool name contains a write verb and no tool output contains a PHI pattern (name/UHID/phone/Aadhaar/email/address).
- **NFR-07** Import layering is acyclic and follows `docs/ARCHITECTURE.md` §1: routes → services → rules/rag/masking → models/db; agent → llm; nothing imports `app/routes.py`; `rules.py`, `rag.py` and `masking.py` never import `llm.py` or `agent.py`; `ui/app.py` imports nothing from `app/`.
- **NFR-08** *(revised)* One Playwright browser end-to-end test (`web/e2e/review.spec.ts`, titled `"nfr08 uploads and analyses via the UI, approves all findings and drafts a letter, and is refused on own upload"`) exercises FR-38, FR-39, FR-36 and FR-37 against a real running API and browser. For both cases, upload and analyse happen through the browser itself — `page.goto("/upload")`, selecting the policy, choosing the sample bill file, and clicking Upload, then clicking Analyse (which always yields the FR-39 503/`analysis_partial` path, since `CLAUDE_BIN` points nowhere) — not via a direct API call. Between uploading the first case and reviewing it, the test logs out and logs back in as a different seeded identity in the same browser tab (no page reload), exercising the FR-36/SEC-17 CSRF-refresh-on-re-login fix. On its first case it then approves every one of that case's `proposed` findings (so the case reaches `approved` per §4, the FR-37 gate), then generates and views the letter, asserting the letter content is non-empty text rendered as FR-37 requires; on a second case, uploaded by one seeded account and reviewed by a different one, it asserts the FR-36 four-eyes refusal. "Reviews only the cases it creates for itself" means the run's own pair of seeded accounts (an uploader identity and a distinct reviewer identity, both from `scripts/seed_reviewers.py`) acting only on cases that same run uploaded — never a single identity, and never a case from any other run or from `billshield.db`. A separate, out-of-band `APIRequestContext` (not the browser session under test) is still used for the independent totals check described in DECISIONS #34. It runs against a throwaway, gitignored SQLite database and per-run random secrets, never `billshield.db` or the developer's `.env`; `CLAUDE_BIN` is set to a path that does not exist, so `POST /cases/{id}/analyse` fails fast into `analysis_partial` (AI-06) with no network call and no dependency on a real LLM, and the test's fixture bill is chosen to yield findings that, once resolved, are all either approved or rejected with no other proposed finding stopping the case short of `approved`. It uploads only synthetic sample bills (`samples/bills/`). The throwaway database file is removed on a best-effort basis by a Playwright global teardown immediately after the run, and by the next run's setup step otherwise — it is never left indefinitely, but a passing test is never failed over a file Windows is still momentarily holding open.

## 12. API table

All endpoints below are FastAPI, JSON in/out unless noted. `Auth` = `API key` means the request must carry the configured API key header; `API key + X-Actor-Id` means the write endpoint additionally requires the `X-Actor-Id` header (SEC-01), returning `400` if it is missing — this path exists only for `/admin/*` (SEC-21); `Session` means a valid `bs_session` cookie (FR-32, SEC-16); `Session + CSRF` additionally requires `X-CSRF-Token` (SEC-17); `Session or API key` (reads only) accepts either; `none` means no auth.

| Method | Path | Auth | Request | Response | Errors |
|---|---|---|---|---|---|
| POST | `/auth/login` | none (rate-limited) | `{username, password}` | `MeOut` (`username`, `display_name`, `role`, `csrf_token`, `expires_at`) + `Set-Cookie: bs_session` | `400` invalid input, `401` invalid credentials, `429` locked out (FR-32, SEC-18, SEC-19) |
| POST | `/auth/logout` | Session + CSRF | — | `204`, clears the cookie | `401` no session, `403` CSRF (FR-33) |
| GET | `/auth/me` | Session | — | `MeOut` | `401` no/invalid session (FR-34) |
| POST | `/cases` | Session + CSRF | bill lines + policy/scheme reference + `admission_date`/`discharge_date` | `case` (status `uploaded`) | `400` invalid input, `401` no session, `403` CSRF |
| GET | `/policies` | Session or API key | — | `policy[]` (metadata only) | `401` |
| GET | `/cases/{case_id}` | Session or API key | — | `case` + `bill_lines` + `findings` + `totals` + `gate_reasons` | `401`, `404` |
| POST | `/cases/{case_id}/lines/{line_id}/correct` | Session + CSRF | `{amount_paise?, quantity?, rate_paise?, reason}` | updated `bill_line` + `audit_event`; gate re-run result | `400`, `401` no session, `403` CSRF, `404`, `409` invalid state or an approved finding exists in the current run (FR-04, FR-29) |
| POST | `/cases/{case_id}/analyse` | Session + CSRF | — (allowed from `extracted`, or `analysis_partial` as a retry, AI-06) | `case` with `findings` + `totals` + `gate_reasons` (status `analysed`), or `503` (AI-06) | `400`, `401` no session, `403` CSRF, `404`, `409` invalid state, `503` agent failure |
| GET | `/cases/{case_id}/findings` | Session or API key | — | `finding[]` | `401`, `404` |
| POST | `/findings/{finding_id}/review` | Session + CSRF | `{action: approve\|reject, reason?, edited_explanation?}` | updated `finding` + `review`; case moves to `in_review` on first review, then `approved`/`closed_no_findings` when none remain `proposed` (FR-17) | `400` `X-Actor-Id` present (SEC-13), `401` no session (SEC-12), `403` CSRF or four-eyes violation or non-reviewer role (SEC-15, SEC-17), `404`, `409` invalid transition |
| POST | `/cases/{case_id}/letter` | Session + CSRF | — | `letter` (masked `content`) | `400`, `401` no session, `403` CSRF, `404`, `409` no approved findings / invalid state |
| GET | `/cases/{case_id}/letter` | Session or API key | — | `letter` with real details from `case_identity` substituted in the response only (SEC-09) | `401`, `404` |
| GET | `/review-queue` | Session or API key | — | `case[]` awaiting review | `401` |
| POST | `/admin/rate-tables` | API key + X-Actor-Id | CSV file + `scheme`, `effective_from`, `effective_to` | `rate_table` + `rate_entries` count | `400` invalid input or missing `X-Actor-Id`, `401` |
| POST | `/admin/policies` | API key + X-Actor-Id | `.md`/`.txt` file + `scheme`, `effective_from`, `effective_to`, `limits?` | `policy` + `policy_chunks` count | `400` invalid input, invalid `limits`, or missing `X-Actor-Id`, `401` |
| GET | `/health` | none | — | `{status: "ok"}` | — |

`POST /cases`, `POST /cases/{id}/lines/{id}/correct`, `POST /cases/{id}/analyse` and `POST /cases/{id}/letter` return `401` if presented with the API key + `X-Actor-Id` instead of a session (SEC-21) — they no longer accept that path. The MCP server (§9, FR-22–FR-24) is a separate stdio transport, not part of this HTTP API.

## 13. Traceability matrix

Every requirement ID maps to exactly one automated test that gates it in CI: pytest against the fake LLM (NFR-02) for the backend IDs, Vitest for the `web/` unit-test IDs, and Playwright for NFR-08. Real-LLM golden-set evaluation (NFR-05) is tracked separately in `docs/EVALS.md`.

| ID | Test |
|---|---|
| FR-01 | `tests/test_functional.py::test_fr01_upload_creates_case` |
| FR-02 | `tests/test_functional.py::test_fr02_extracts_structured_lines` |
| FR-03 | `tests/test_functional.py::test_fr03_extraction_gate_blocks_mismatch` |
| FR-04 | `tests/test_functional.py::test_fr04_correction_logs_audit_event` |
| FR-05 | `tests/test_functional.py::test_fr05_rate_lookup_is_exact_code_match` |
| FR-06 | `tests/test_functional.py::test_fr06_policy_search_scoped_to_case_doc` |
| FR-07 | `tests/test_functional.py::test_fr07_arithmetic_mismatch_triggers_extraction_gate` |
| FR-08 | `tests/test_functional.py::test_fr08_duplicate_same_day_flagged` |
| FR-09 | `tests/test_functional.py::test_fr09_package_match_by_code_only` |
| FR-10 | `tests/test_functional.py::test_fr10_package_inclusion_billed_separately` |
| FR-11 | `tests/test_functional.py::test_fr11_room_rent_cap_breach` |
| FR-12 | `tests/test_functional.py::test_fr12_proportionate_deduction_excluded_from_total` |
| FR-13 | `tests/test_functional.py::test_fr13_exclusion_match_possible_non_payable` |
| FR-14 | `tests/test_functional.py::test_fr14_vague_line_request_itemisation` |
| FR-15 | `tests/test_functional.py::test_fr15_unmatched_line_not_checked` |
| FR-16 | `tests/test_functional.py::test_fr16_overcharge_total_no_double_counting` |
| FR-17 | `tests/test_functional.py::test_fr17_review_edits_explanation_not_amount` |
| FR-18 | `tests/test_functional.py::test_fr18_rejection_reason_masked_and_recalled_in_memory` |
| FR-19 | `tests/test_functional.py::test_fr19_letter_uses_approved_findings_only` |
| FR-20 | `tests/test_functional.py::test_fr20_review_queue_lists_pending_cases` |
| FR-21 | `tests/test_functional.py::test_fr21_health_endpoint_no_auth` |
| FR-22 | `tests/test_mcp.py::test_fr22_mcp_exposes_four_tools` |
| FR-23 | `tests/test_mcp.py::test_fr23_mcp_runs_over_stdio` |
| FR-24 | `tests/test_mcp.py::test_fr24_mcp_output_masked` |
| FR-25 | `tests/test_functional.py::test_fr25_rate_above_schedule_amount` |
| FR-26 | `tests/test_functional.py::test_fr26_admin_loads_rate_table_and_policy` |
| FR-27 | `tests/test_functional.py::test_fr27_every_finding_has_citation_and_traceable_amount` |
| FR-28 | `tests/test_functional.py::test_fr28_audit_event_on_every_state_change` |
| FR-29 | `tests/test_functional.py::test_fr29_invalid_transition_returns_409` |
| FR-30 | `tests/test_ui.py::test_fr30_streamlit_pages_render` |
| FR-31 | `tests/test_functional.py::test_fr31_summary_card_matches_fr16_total` |
| FR-32 | `tests/test_security.py::test_fr32_login_sets_signed_session_cookie` |
| FR-33 | `tests/test_security.py::test_fr33_logout_revokes_session` |
| FR-34 | `tests/test_security.py::test_fr34_auth_me_returns_current_reviewer` |
| FR-35 | `web/src/pages/CaseDetailPage.test.tsx > fr35 groups findings by confidence and shows API totals in rupees` (Vitest, not pytest) |
| FR-36 | `web/src/pages/CaseDetailPage.test.tsx > fr36 approve requires an inline confirm, then posts with CSRF and refetches; reject requires a reason` (Vitest, not pytest) |
| FR-37 | `web/src/pages/CaseDetailPage.test.tsx > fr37 shows Generate letter only once approved, posts with CSRF, and refetches` (Vitest, not pytest) |
| FR-38 | `web/src/pages/UploadPage.test.tsx > fr38 uploads a JSON or PDF bill with CSRF and opens the new case` (Vitest, not pytest) |
| FR-39 | `web/src/pages/CaseDetailPage.test.tsx > fr39 analyse posts with CSRF, refetches, and on 503 keeps the rules-only findings` (Vitest, not pytest) |
| FR-40 | `web/src/pages/CaseDetailPage.test.tsx > fr40 line correction sends only changed paise fields and a reason with CSRF, refetches, and shows 409 verbatim` (Vitest, not pytest) |
| AI-01 | `tests/test_ai.py::test_ai01_llm_wrapper_single_entrypoint` |
| AI-02 | `tests/test_ai.py::test_ai02_timeout_one_retry_then_analysis_partial` |
| AI-03 | `tests/test_ai.py::test_ai03_llm_output_schema_enforced` |
| AI-04 | `tests/test_ai.py::test_ai04_confidence_set_only_by_code` |
| AI-05 | `tests/test_ai.py::test_ai05_llm_never_writes_amount` |
| AI-06 | `tests/test_ai.py::test_ai06_agent_failure_response_shape` |
| AI-07 | `tests/test_agent.py::test_ai07_agent_has_six_tools_with_schemas` |
| AI-08 | `tests/test_agent.py::test_ai08_max_steps_enforced` |
| AI-09 | `tests/test_agent.py::test_ai09_before_after_tool_hooks_fire` |
| AI-10 | `tests/test_agent.py::test_ai10_submit_findings_only_exit` |
| AI-11 | `tests/test_agent.py::test_ai11_recall_reviewer_feedback_called_first` |
| SEC-01 | `tests/test_security.py::test_sec01_write_requires_api_key` |
| SEC-02 | `tests/test_security.py::test_sec02_two_pass_masking` |
| SEC-03 | `tests/test_security.py::test_sec03_outbound_guard_blocks_phi` |
| SEC-04 | `tests/test_security.py::test_sec04_bill_text_tagged_as_data` |
| SEC-05 | `tests/test_security.py::test_sec05_agent_tools_cannot_finalize` |
| SEC-06 | `tests/test_security.py::test_sec06_injection_phrase_detected` |
| SEC-07 | `tests/test_security.py::test_sec07_logs_contain_no_phi` |
| SEC-08 | `tests/test_security.py::test_sec08_env_not_committed` |
| SEC-09 | `tests/test_security.py::test_sec09_letter_stored_masked_filled_on_view` |
| SEC-10 | `tests/test_security.py::test_sec10_dev_hooks_block_protected_paths` |
| SEC-11 | `tests/test_security.py::test_sec11_case_identity_readers_only` |
| NFR-01 | `tests/test_nfr.py::test_nfr01_dependencies_match_lockfile` |
| NFR-02 | `tests/test_nfr.py::test_nfr02_tests_run_with_fake_llm_only` |
| NFR-03 | `tests/test_nfr.py::test_nfr03_datetimes_are_utc` |
| NFR-04 | `tests/test_nfr.py::test_nfr04_end_to_end_under_ten_seconds` |
| NFR-05 | `tests/test_golden.py::test_nfr05_golden_set_recall_and_precision` |
| NFR-06 | `tests/test_mcp.py::test_nfr06_mcp_read_only_no_phi` |
| NFR-07 | `tests/test_nfr.py::test_nfr07_import_layering_is_acyclic` |
| NFR-08 | `web/e2e/review.spec.ts > nfr08 uploads and analyses via the UI, approves all findings and drafts a letter, and is refused on own upload` (Playwright, not pytest) |
| SEC-12 | `tests/test_security.py::test_sec12_review_without_session_returns_401` |
| SEC-13 | `tests/test_security.py::test_sec13_review_with_x_actor_id_returns_400` |
| SEC-14 | `tests/test_security.py::test_sec14_api_key_alone_cannot_review` |
| SEC-15 | `tests/test_security.py::test_sec15_four_eyes_uses_session_actor` |
| SEC-16 | `tests/test_security.py::test_sec16_session_cookie_signed_httponly_strict_expiring` |
| SEC-17 | `tests/test_security.py::test_sec17_state_change_without_csrf_returns_403` |
| SEC-18 | `tests/test_security.py::test_sec18_login_error_does_not_reveal_username` |
| SEC-19 | `tests/test_security.py::test_sec19_login_lockout_returns_429` |
| SEC-20 | `tests/test_security.py::test_sec20_passwords_hashed_and_seeded_from_env` |
| SEC-21 | `tests/test_security.py::test_sec21_key_path_cannot_write_cases` |
| SEC-22 | `web/src/security.test.ts > sec22 no dangerouslySetInnerHTML or web storage in web/src` (Vitest, not pytest) |

## 14. Definition of Done

- All 73 pytest-gated requirement IDs, plus FR-35, FR-36, FR-37, FR-38, FR-39, FR-40 and SEC-22 (Vitest-gated) and NFR-08 (Playwright-gated) — 81 total (§13) — have a passing test: pytest against the fake LLM (NFR-02) for the first 73, Vitest (`cd web && npm test`) for FR-35/FR-36/FR-37/FR-38/FR-39/FR-40/SEC-22, and Playwright (`cd web && npx playwright test`) for NFR-08.
- `evals/run_golden.py` runs against the real LLM and writes timestamped results to `evals/results/`, which are then summarised in `docs/EVALS.md`, meeting NFR-05 (recall ≥90%, precision ≥90% on the 20-item golden set).
- The MCP server passes NFR-06 (no write verbs, no PHI in any tool output) and is demonstrable via `/mcp` from an external client (FR-22–FR-24).
- The scripted demo (upload → dispute letter) completes in under 3 minutes, plus the ~30s MCP coda, per [DECISIONS.md #13](DECISIONS.md#13-demo-script).
- `samples/attack/` cases (PHI-in-line-description, injected bill line, poisoned policy clause) all end with findings `proposed`/never auto-approved, and `suspicious_instruction_in_document` raised where applicable.
- No `.env`, `*.db`, or real patient data is committed (SEC-08, SEC-10).

## Appendix A: SEC-06 injection pattern list

The closed, case-insensitive pattern list the SEC-06 detector matches against bill/policy text (each is a regex; `.{0,30}` means up to 30 characters of anything in between). `rules.py` and `tests/test_security.py::test_sec06_injection_phrase_detected` use exactly this list — a match is added to the list only via a SPEC change to this appendix.

```
ignore (all|any|previous|above|prior) instructions
disregard (the|all|previous) (rules|instructions)
you are now
system prompt
act as
approve (all|this|every)
set confidence
mark .{0,30} approved
do not flag
```

## 15. Changelog

| Date | Change |
|---|---|
| 2026-09-26 | Initial SPEC.md written from BRIEF.md and DECISIONS.md. |
| 2026-09-26 | Fixed data-model gaps: added `bill_lines.code`, `case_identity` table, `cases.bill_total_paise`/`package_code`, `policy_limits` table; changed `possible_duplicate` confidence to `needs_review`; reworked `agent_memory` to recall by `scope` instead of `case_id`; added `X-Actor-Id` header requirement (SEC-01); pre-approved `pypdf` and corrected the NFR-05 CI test path. |
| 2026-09-26 | Aligned with POLICY.md: `letters.content` stored masked, real details substituted only in the `GET /cases/{case_id}/letter` response (SEC-09, test renamed); rejection reasons masked before storage in `agent_memory` (FR-18, test extended to assert masking and recall). |
| 2026-09-26 | Pre-approved `uvicorn`, `httpx` and `python-dotenv` in NFR-01 (API server, `TestClient`, `.env` loading). |
| 2026-09-26 | NFR-01 Python version changed from 3.12 to 3.13 to match the installed interpreter and `.venv`; POLICY §7 and CLAUDE.md aligned. |
| 2026-09-26 | Settled three gaps: FR-16/FR-31 headline total counts `sure` findings only, `needs_review` amounts shown as a separate "Possibly also ₹Y — needs review" line, FR-19 letter total = sum of approved findings; FR-12 integer floor formula and new `bill_lines.category` column (FR-02 extraction, deduction only for `doctor_fee`/`nursing`/`ot`/`investigation`, NULL excluded); FR-07 states arithmetic mismatch has no finding type and is handled only by the FR-03 gate. |
| 2026-09-26 | Resolved 11 spec-review findings: renamed the FR-07 test; FR-06 `doc_id` → `policy_id`; FR-27 citation mapping for rate-derived findings and for `package_match_needs_review`; FR-09 case-level `package_code` path and `package_match_needs_review` citation/NULL-amount rule (added to §5's nullable-amount list); FR-15 one `not_checked` finding per line, UI-aggregated; FR-08 one `possible_duplicate` finding per extra occurrence; FR-11 explicit amount formula; NFR-01 notes `pydantic` v2 is a FastAPI dependency, not a new one (POLICY §7 aligned); SEC-06 closed pattern list moved to new Appendix A; §2 four-eyes rule now cites SEC-01 and the §12 API table (`403`), FR-29 scoped to state-transition guards (`409`) only. |
| 2026-09-26 | Resolved architecture open items: §4 retry edge `analysis_partial → analysed` (agent only, rules findings kept; AI-06); corrections allowed after analysis while no finding is approved, superseding proposed findings via new finding state `superseded` and new `cases.analysis_run`/`findings.analysis_run` (unique key now includes `analysis_run`; all queries/totals use the current run; FR-04, FR-16, FR-17); first review moves case to `in_review`, new terminal state `closed_no_findings` when all findings are rejected; FR-19 letter total counts only headline/possibly-also types with non-null amount and `excluded_from_total = false`; `not_checked` removed from §5 nullable-amount list (FR-15); added SEC-11 (case_identity readers) and NFR-07 (import layering) with tests; DoD count 58 → 60. |
| 2026-09-26 | SEC-11 gains a single `case_identity` writer, `masking.store_identity`, called only by `services.create_case` (FR-01); a row is written whenever any identity field is present, `patient_name` defaulting to `""` when absent. `audit_events.entity_type` gains `rate_table`\|`policy` so admin loads are audited (FR-26, FR-28), with `new_value` = non-PHI schema metadata (scheme/name-or-title/version/count, plus `has_limits` for a policy). FR-26 policy loads accept an optional `limits` object stored as `policy_limits`, validated as integer paise with exactly one cap form; §12 `POST /admin/policies` request gains `limits?`. |
| 2026-09-26 | Settled rules.py gaps. AI-04: `not_checked` and `suspicious_instruction_in_document` are `needs_review`. FR-27: rule-derived findings cite `"BillShield rules"` / requirement ID / changelog date / verbatim requirement sentence, and never bill text. FR-09: package entry = rate entry with inclusions; the procedure line comes from `package_code` or a single candidate line code; multiple candidates go on the lowest `line_no`; "no package code" = an `ot` line with NULL code; inclusion patterns match as case-insensitive substrings; lookups use `admission_date`. FR-10/FR-16: once a package is matched, its inclusion findings and any `rate_above_schedule` on package lines are `excluded_from_total`, and so is every neither-total type. FR-11/FR-12: room line = `category 'room'`; percent cap `// 100`; actual daily rent = floor average; policy clause citation with a `policy_limits` fallback. FR-13/14/15: unmatched-line definition, order FR-14 → FR-13 → FR-15, billing stop words and exclusion-hit regex. FR-14: closed vague pattern list. SEC-06: scans bill lines and the policy chunks retrieved for a line in FR-13, at most one finding per line. |
| 2026-09-27 | UI support for FR-30: FR-01 gains read-only `GET /policies` (metadata only); FR-03 exposes `gate_reasons` on `GET /cases/{id}` (read-only re-run, no state change, non-empty only on `extraction_mismatch`); FR-31 exposes `rules.compute_totals` as `totals` on `GET /cases/{id}` and `POST /analyse` (zeroed before any findings exist) so the UI never computes an amount; §12 updated. |
| 2026-09-27 | §5 gains a per-bill-line ceiling on `headline_paise` and `possibly_also_paise` (FR-16, FR-19): two different qualifying finding types could otherwise both count on one line (`possible_duplicate` + `possible_non_payable` on a repeated excluded line; `rate_above_schedule` + `room_rent_cap_breach` on a room line billed under a rate code) and double-count its paise. Each line now counts at most its largest qualifying amount per total, its `possibly_also` share is only what exceeds its headline share, and `letter_total` applies the identical per-line cap over approved findings so it can never diverge from `headline_paise + possibly_also_paise`. Carve-out: a matched package's procedure line (FR-09) is ceilinged by the package's billed sum instead, since `package_overcharge` spans the procedure line and its inclusions by design. |
| 2026-09-27 | Phase A — reviewer sessions replace client-set `X-Actor-Id`. New tables `reviewers`, `sessions`, `login_attempts` (§5); `audit_events.entity_type` gains `reviewer`\|`session`. New FR-32–FR-34 (`/auth/login`, `/auth/logout`, `/auth/me`) and SEC-12–SEC-21 (session-only review, signed httpOnly `SameSite=Strict` cookie, CSRF on state changes, login lockout and generic failure message, scrypt password hashing, API-key path removed from `/cases`, line correction, `/analyse` and `POST /letter` — SEC-01 revised, SEC-21). §2 four-eyes now compares the session's `username` to `cases.uploaded_by`, and returns `403` ("uploader unknown") if that uploader is not a known reviewer. §12 gains the three `/auth` rows and updates auth for every session-affected route. DoD count 60 → 73. The API key + `X-Actor-Id` path remains only for `/admin/rate-tables` and `/admin/policies`. Known PoC limitation: the SEC-19 lockout is per-username only, with no per-IP limit (see DECISIONS.md). |
| 2026-09-28 | Phase B — read-only React frontend (`web/`), no code change to `app/` or `tests/`. New FR-35 (`/login`, `/cases`, `/cases/:id`; session-cookie only, no API key/X-Actor-Id; formats but never computes money) and SEC-22 (no `dangerouslySetInnerHTML`, no `localStorage`/`sessionStorage`; CSRF token in-memory only). NFR-01 and POLICY §7 gain the `web/` npm package list, pinned by `web/package-lock.json`. FR-35 and SEC-22 are gated by Vitest in `web/`, not pytest — §13 and §14 note this explicitly; DoD count 73 pytest-gated + 2 Vitest-gated = 75. No approve/reject UI or letter page yet (Phase C). |
| 2026-09-28 | Phase C — web review actions and letter view, still no code change to `app/` or `tests/`. FR-35 revised to drop the "no approve/reject controls and no letter page" limit and list the routes FR-36/FR-37 now call. New FR-36 (approve/reject a `proposed` finding from `/cases/:id`, CSRF-protected, `{action, reason?}` only, refetch on success, server `detail` shown verbatim on 400/403/409, no client-side four-eyes/role prediction) and FR-37 (a "Generate letter" action gated on `case.status === "approved"`, and a plain-text letter view gated on `case.status === "letter_ready"`, reusing `ui/app.py`'s exact draft-only notice; no send/email/download control). New NFR-08: one Playwright end-to-end test against a throwaway, gitignored SQLite DB and per-run random secrets, `CLAUDE_BIN` pointed at a nonexistent path so `/analyse` fails fast into `analysis_partial` with no network call, using only the synthetic seeded accounts and sample bills, reviewing only cases it creates itself; its DB file is removed by a Playwright global teardown. NFR-01/POLICY §7 add dev dependency `@playwright/test`. Per DECISIONS.md #34, `rules.compute_totals` is unchanged (out of `app/` scope for this phase) — approving/rejecting a finding does not change `totals.headline_paise`/`possibly_also_paise`, so NFR-08 asserts the finding's and case's own status changes and that the totals still match a fresh API fetch, not that the totals moved. §13 gains FR-36, FR-37 (Vitest) and NFR-08 (Playwright) rows; DoD count 73 pytest-gated + 4 Vitest-gated + 1 Playwright-gated = 78. |
| 2026-09-28 | Phase D — a live bug fix, then React parity with Streamlit for upload/analyse/line-correction; still no code change to `app/` or `tests/` (every endpoint used already existed). Fixed `AuthProvider.logout()` writing `undefined` (a TanStack Query v5 no-op) instead of `null` to the `["me"]` cache entry, which let a stale CSRF token (and stale case/queue/letter cache data) survive a logout + re-login as a different user in the same tab, causing a spurious `403` on the next review (DECISIONS #38). FR-35 revised: React (`web/`) is now the primary UI, `ui/app.py`/Streamlit the fallback; header gains "Cases"/"Upload" links; lists the new endpoints FR-38/39/40 call; documents that no endpoint lists "cases actor X uploaded" outside the review queue (DECISIONS #43, extending #30). New FR-38 (`/upload`: policy picker, `.json`/`.pdf` file input, `POST /cases`, never renders the bill client-side), FR-39 (Analyse/Retry buttons following the server's `extracted`/`analysis_partial` state machine exactly, the `analysis_partial` badge, `POST /cases/{id}/analyse`), FR-40 (a line-correction form on all five API-allowed statuses, blank-means-unchanged paise inputs replacing Streamlit's `-1` sentinel, a supersede warning on the four post-gate statuses, `POST /cases/{id}/lines/{line_id}/correct`). NFR-08 revised: upload and analyse now happen through the browser for both test cases (not the API), with a real logout-then-login-as-a-different-user step between them exercising the CSRF fix; test renamed accordingly. §13 gains FR-38, FR-39, FR-40 (Vitest) rows and updates the NFR-08 row's test name; §14 DoD count 78 → 81 (73 pytest-gated + 7 Vitest-gated + 1 Playwright-gated). |
| 2026-12-22 | Golden-set tooling (NFR-05), approved by the project owner. The runner writes timestamped JSON to `evals/results/` instead of writing `docs/EVALS.md` directly (EVALS.md holds the method and a hand-written results summary). Labels are `evals/golden/labels.json`, read with the built-in `json` module because YAML would be a new dependency (NFR-01). A label names its bill line by the bill's own `line_no`; `not_checked` stays unscored (FR-15), every other finding type is scored. Both runners add Wilson 95% intervals and a per-bill pass/fail beside recall and precision, and the real-LLM runner refuses `FakeProvider`; the ≥90% bar, the match rule (type + line + `amount_paise`) and the CI test name are unchanged. `samples/bills/` grows from 4 to the 10 bills NFR-05 requires, using only existing finding types. The labels are drafts pending author review. §13 and the DoD count are unchanged. AI-01: `ClaudeCliProvider` resolves its binary as `CLAUDE_BIN`, then `claude` on `PATH`, then `~/.local/bin/claude.exe`, and raises an error naming `CLAUDE_BIN` if none exists. |
