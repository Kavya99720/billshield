# BillShield — Architecture

**Status:** target architecture. As of 2026-09-26 no application code exists yet; this document is the build map for it. [SPEC.md](SPEC.md) is the contract and [POLICY.md](POLICY.md) holds the binding rules. If this document disagrees with either, they win and this file gets fixed. Design decisions with trade-offs are in [adr/](adr/).

## 1. Module map

| File | Owns | Requirement IDs |
|---|---|---|
| `app/main.py` | FastAPI app factory, router mount, `/health` | FR-21 |
| `app/db.py` | Engine and session factory, SQLite pragmas (foreign keys on), UTC clock helper | NFR-03 |
| `app/models.py` | SQLAlchemy 2 tables from SPEC §5 with their CHECKs (integer paise ≥ 0, citation/line CHECK, unique keys including `analysis_run`) | §5, FR-27 |
| `app/schemas.py` | pydantic v2 request/response models; no `case_identity` field ever appears | §12, FR-24 |
| `app/auth.py` | API-key check for `/admin/*`, and the session/CSRF/four-eyes-role dependencies used by every other write and read route (`401`/`400`/`403`) | SEC-01, SEC-12–SEC-21 |
| `app/accounts.py` | Reviewer accounts, scrypt password hashing, session issuance/resolution/revocation, signed cookie, CSRF token, login lockout | FR-32–FR-34, SEC-16–SEC-20 |
| `app/routes.py` | HTTP only: parse, call a service, map domain errors to `400/403/404/409/503`; `/auth/login`, `/auth/logout`, `/auth/me` call `app/accounts.py` directly (thin auth CRUD, no case/finding logic) | §12, AI-06, FR-32-FR-34 |
| `app/services.py` | Case and finding state machines and the single transition guard; audit writer; upload; policy listing; line correction (supersede, `analysis_run`++, gate re-run); case detail (with `rules.compute_totals` and `gate_reasons`); analyse orchestration and retry; review with the four-eyes check and the `in_review` → `approved` / `closed_no_findings` transitions; `agent_memory` write; review queue; admin loaders | FR-01, FR-03, FR-04, FR-17, FR-18, FR-20, FR-26, FR-28, FR-29, FR-31, §2 |
| `app/extract.py` | Bill text (pypdf) → structured lines + `category`; deterministic parser first, LLM fallback through `llm.py` | FR-02 |
| `app/rules.py` | Every deterministic check and **every amount and total**: extraction gate / `check_arithmetic`, duplicates, package match, inclusion billed separately, room-rent cap, proportionate deduction, non-payable (via `rag`), itemisation, `not_checked`, rate-above-schedule, SEC-06 detector, supersession flags, `compute_totals`, `letter_total`; sets confidence | FR-03, FR-05, FR-07–FR-16, FR-19, FR-25, FR-27, FR-31, SEC-06, AI-04 |
| `app/rag.py` | Policy chunking at load; hand-written BM25 over `policy_chunks` filtered by `policy_id`, `scheme` and effective date; exact rate lookup by code | FR-05, FR-06, FR-26 |
| `app/masking.py` | Pass 1 (**reads `case_identity`**) and pass 2 regex; `store_identity` (**the only writer of `case_identity`**, called by `services.create_case`); date → day offset; `scan()` used by the outbound guard; masks rejection reasons before memory write | SEC-02, SEC-11, FR-01, FR-18 |
| `app/llm.py` | The single LLM entrypoint: provider interface (`ClaudeCliProvider`, which finds its binary via `CLAUDE_BIN`, then `PATH`, then `~/.local/bin/claude.exe`, on first call; `FakeProvider`; later an API provider), outbound PHI guard, `<bill_data>`/`<policy_text>` wrapping and data-only system prompt, strict JSON schema, 120 s timeout + one retry | AI-01, AI-02, AI-03, SEC-03, SEC-04, SEC-07 |
| `app/agent.py` | ReAct loop, the 6 tools with JSON schemas, `before_tool`/`after_tool` hooks, `MAX_STEPS = 8`, recall-first; `submit_findings` attaches `explanation` text to existing finding IDs only (no amount or confidence field in its schema) | AI-05, AI-07–AI-11, SEC-05 |
| `app/letters.py` | Render the masked letter from approved findings (stored masked); view-time substitution of real details (**reads `case_identity`**) | FR-19, SEC-09, SEC-11 |
| `mcp_server.py` | stdio MCP server, 4 read-only tools, every output passed through `masking` | FR-22, FR-23, FR-24, NFR-06 |
| `ui/app.py` | Streamlit UI; talks to the API over `httpx` only and imports nothing from `app/` | FR-30, FR-31 |
| `web/` | React/TS frontend: login, case list, case detail, approve/reject a finding, draft letter view (FR-36, FR-37); talks to the API over HTTP via a same-origin `/api` dev proxy only, imports nothing from `app/` or `ui/`, uses only the session cookie (never the API key) | FR-35, FR-36, FR-37, SEC-22 |
| `web/e2e/` | One Playwright browser end-to-end test against a throwaway DB and a second uvicorn instance; never touches `billshield.db` or the developer's `.env` | NFR-08 |
| `scripts/` | `load_reference_data.py` (calls the `services` admin loaders), `seed_samples.py` (loads `samples/`) | FR-26 |
| `evals/run_golden.py` | Golden set against the real LLM in a throwaway DB; refuses `FakeProvider`; writes timestamped JSON to `evals/results/` (see [EVALS.md](EVALS.md)) | NFR-05 |
| `evals/scoring.py` | Pure label validation, finding matching (type + `line_no` + `amount_paise`), per-bill pass/fail, recall/precision and Wilson 95% intervals; shared by the runner and `tests/test_golden.py` | NFR-05 |
| `evals/golden/labels.json` | Draft expected findings for every bill in `samples/bills/` | NFR-05 |

### Import layering (NFR-07)

```mermaid
graph TD
    main --> routes
    main --> db
    routes --> auth
    routes --> schemas
    routes --> services
    routes --> accounts
    auth --> accounts
    accounts --> models
    accounts --> db
    services --> extract
    services --> agent
    services --> letters
    services --> rules
    services --> rag
    services --> masking
    services --> models
    extract --> llm
    extract --> models
    agent --> llm
    agent --> rules
    agent --> rag
    agent --> masking
    agent --> models
    letters --> rules
    letters --> masking
    letters --> models
    llm --> masking
    rules --> rag
    rules --> models
    rag --> models
    masking --> models
    models --> db
    mcp_server --> rules
    mcp_server --> rag
    mcp_server --> masking
    mcp_server --> models
    mcp_server --> db
```

Rules, checked by `tests/test_nfr.py::test_nfr07_import_layering_is_acyclic` (it parses imports with `ast`):

- The graph above is a DAG, with no cycles.
- Nothing imports `routes`. `mcp_server`, `scripts/` and `evals/` never import `routes`, and `mcp_server` never imports `services`, so it has no path to a write.
- `rules`, `rag` and `masking` never import `llm` or `agent`, so deterministic code cannot reach the LLM.
- `accounts` imports only `models` and `db`; it never imports `llm`, `agent`, `rules`, `rag` or `masking`.
- `models` imports only `db`. `ui/app.py` imports nothing from `app/`.
- Only `masking` and `letters` reference the `CaseIdentity` model (SEC-11, `tests/test_security.py::test_sec11_case_identity_readers_only`).

## 2. Sequence: `POST /cases/{case_id}/analyse`

The extraction gate (FR-03) runs at upload and after every line correction (FR-04), not here. A case reaches `extracted` only after the gate passes, and analyse refuses any other entry state.

```mermaid
sequenceDiagram
    autonumber
    participant UI as ui/app.py
    participant R as routes
    participant A as auth
    participant S as services
    participant RU as rules
    participant RG as rag
    participant AG as agent
    participant M as masking
    participant L as llm
    participant C as Claude CLI
    participant DB as SQLite

    UI->>R: POST /cases/{id}/analyse
    R->>A: API key + X-Actor-Id
    A-->>R: ok (else 401 / 400)
    R->>S: analyse(case_id, actor)
    S->>DB: load case
    Note over S: status must be extracted or analysis_partial, else 409 (FR-29)<br/>gate already passed at upload/correction (FR-03)
    alt status = extracted (first run)
        S->>RU: detect_injection(bill + policy text) (SEC-06)
        S->>RU: run_rules(case, current analysis_run)
        RU->>RG: rate lookup by exact code (FR-05)
        RU->>RG: BM25 search_policy for exclusions (FR-06, FR-13)
        RU-->>S: findings with amounts, confidence, citations, excluded_from_total
        S->>DB: insert findings (proposed) + audit events, COMMIT (AI-02)
    else status = analysis_partial (retry, AI-06)
        Note over S: rules findings kept, not recomputed
    end
    S->>AG: run(case_id)
    loop at most MAX_STEPS = 8 (AI-08)
        Note over AG: step 1 must be recall_reviewer_feedback (AI-11)
        AG->>AG: before_tool: count step, validate input schema (AI-09)
        AG->>DB: tool call (get_bill, search_rates, search_policy, check_arithmetic, recall_reviewer_feedback)
        AG->>M: after_tool: mask pass 1 + 2, dates to day offsets (SEC-02)
        AG->>L: next step, tool output inside bill_data / policy_text tags (SEC-04)
        L->>M: guard scan(payload) (SEC-03)
        alt PHI found
            L-->>AG: fail, error_code phi_guard_blocked
        else clean
            L->>C: subprocess, 120 s timeout, 1 retry (AI-02)
            C-->>L: JSON
            L->>L: validate strict schema (AI-03)
            L-->>AG: tool choice or submit_findings
        end
    end
    alt submit_findings called (AI-10)
        AG-->>S: explanations by finding_id (no amounts, no confidence)
        S->>DB: set explanation, case to analysed, audit, COMMIT
        S-->>R: case + findings
        R-->>UI: 200
    else timeout, bad JSON, guard block, or MAX_STEPS without submit
        AG-->>S: AgentFailure(error_code)
        S->>DB: case to analysis_partial, audit, COMMIT (rules findings stay)
        Note over S: log case_id + error_code only (SEC-07)
        S-->>R: AgentFailure
        R-->>UI: 503 {detail, case_id} (AI-06)
    end
```

## 3. Trust boundaries

```mermaid
flowchart LR
    subgraph U["Untrusted input"]
        B["Bill file / lines<br/>(may hold PHI or injection text)"]
        P["Policy documents"]
        RR["Reviewer reasons +<br/>edited explanations"]
        LO["LLM output"]
    end
    subgraph T["Trusted process (local)"]
        SV["services"]
        RU["rules.py<br/>amounts, confidence, SEC-06"]
        MK["masking.py<br/>pass 1 + pass 2"]
        GD["llm.py<br/>outbound guard + schema"]
        LT["letters.py"]
        CI[("case_identity")]
        DB[("SQLite")]
    end
    subgraph X["Leaves the process"]
        CL["Claude CLI / API"]
        MC["MCP client (stdio)"]
        VW["Letter view response"]
    end
    B --> SV
    P --> SV
    RR --> MK
    SV --> RU
    SV --> MK
    MK --> GD
    GD -- "masked, tagged payload only" --> CL
    CL --> LO
    LO -- "schema-validated text only" --> SV
    CI -. "read: pass 1" .-> MK
    CI -. "read: view substitution" .-> LT
    LT --> VW
    DB --> MK
    MK -- "masked output" --> MC
```

| Boundary | Rule | IDs |
|---|---|---|
| Bill and policy text in | Treated as data. SEC-06 detector runs over it; it reaches the LLM only masked and inside `<bill_data>` / `<policy_text>` tags with a data-only system prompt | SEC-04, SEC-06 |
| Reviewer text in | Rejection reasons are masked (pass 1 + 2) before being written to `agent_memory` | FR-18, SEC-02 |
| LLM output in | Strict JSON schema; only explanation text is accepted; no field for amount, confidence or status; cannot approve anything | AI-03, AI-04, AI-05, SEC-05 |
| Out to LLM | Only `llm.py` sends anything. The guard re-scans the final payload immediately before the call and blocks on any known case value or PHI pattern | AI-01, SEC-03 |
| Out to MCP | Four read-only tools; `patient_ref` only; text fields passed through masking | FR-22–FR-24, NFR-06 |
| Out to user | Real patient details appear only in the `GET /cases/{id}/letter` response and are never persisted or sent to the LLM | SEC-09 |
| `case_identity` reads | Only `masking` pass 1 and `letters` view rendering | SEC-11 |
| Logs and audit | `case_id` + `error_code` only; audit values PHI-free and append-only | SEC-07, FR-28 |

## 4. State machines (SPEC §4)

Every transition not drawn returns `409` (FR-29). Every transition writes an audit event (FR-28).

### Case

```mermaid
stateDiagram-v2
    [*] --> uploaded: POST /cases (FR-01)
    uploaded --> extraction_mismatch: gate fails (FR-03)
    uploaded --> extracted: gate passes
    extraction_mismatch --> extraction_mismatch: correction, gate fails (FR-04)
    extraction_mismatch --> extracted: correction, gate passes
    extracted --> analysed: POST analyse, agent succeeds
    extracted --> analysis_partial: POST analyse, agent fails (AI-06)
    analysis_partial --> analysed: retry, agent only, succeeds
    analysis_partial --> analysis_partial: retry, agent fails again
    analysed --> in_review: first POST review (FR-17)
    analysis_partial --> in_review: first POST review
    extracted --> uploaded: correction, analysis_run + 1
    analysed --> uploaded: correction, no approved finding
    analysis_partial --> uploaded: correction, no approved finding
    in_review --> uploaded: correction, no approved finding
    in_review --> approved: none proposed, at least one approved
    in_review --> closed_no_findings: none proposed, all rejected
    approved --> letter_ready: POST letter (FR-19)
    letter_ready --> [*]
    closed_no_findings --> [*]
```

A correction that moves a case to `uploaded` re-runs the gate in the same request, so the case immediately continues to `extracted` or `extraction_mismatch`.

### Finding

```mermaid
stateDiagram-v2
    [*] --> proposed: rules.py (analysis_run = current)
    proposed --> approved: reviewer approves
    proposed --> rejected: reviewer rejects (reason to agent_memory, FR-18)
    proposed --> superseded: line correction starts new run (FR-04)
    approved --> [*]
    rejected --> [*]
    superseded --> [*]
```

`superseded` findings are never deleted. All queries, totals, the review queue, letters and MCP tools use only the case's current `analysis_run` (SPEC §5).

## 5. Totals flow

All totals are computed in `rules.py`, over findings of the current `analysis_run`, in integer paise ([ADR 0001](adr/0001-money-as-integer-paise-llm-never-writes-amounts.md)).

```mermaid
flowchart LR
    F["Findings<br/>(current analysis_run)"] --> SUP["rules: mark superseded line findings<br/>excluded_from_total = true"]
    SUP --> H["Headline<br/>sum of sure, not excluded"]
    SUP --> PA["Possibly also<br/>possible_duplicate + possible_non_payable<br/>+ package_match_needs_review (non-null)"]
    SUP --> SEP["Shown separately<br/>deduction, itemisation, not_checked,<br/>suspicious (no amount)"]
    H --> CARD["Summary card<br/>You may be overcharged X (FR-31)"]
    PA --> CARD2["Possibly also Y, needs review"]
    SUP --> AP{"Reviewer approves"}
    AP --> LT["Letter total (FR-19)<br/>approved, headline or possibly-also type,<br/>non-null, not excluded"]
    AP --> LI["Listed in letter as information only"]
```

| Bucket | Finding types | Rule | IDs |
|---|---|---|---|
| Headline | `rate_above_schedule`, `package_overcharge`, `room_rent_cap_breach` (and `package_inclusion_billed_separately`, always superseded) | `sure` and `excluded_from_total = false`. When a `package_overcharge` exists, its inclusion-line findings and any `rate_above_schedule` on those lines are excluded, so every paise is counted once | FR-16 |
| Possibly also | `possible_duplicate`, `possible_non_payable`, `package_match_needs_review` | `needs_review`, non-null amounts, never folded into the headline | FR-16, FR-31 |
| Shown separately | `estimated_proportionate_deduction`, `request_itemisation`, `not_checked` (UI: `N items, ₹X`), `suspicious_instruction_in_document` | In neither total | FR-12, FR-14, FR-15, FR-31, SEC-06 |
| Letter | Approved findings of headline / possibly-also types | Non-null, `excluded_from_total = false`; approved informational findings are listed, never summed | FR-19 |

The summary card headline must equal the headline total (FR-31); rupee formatting is display only — in the UI and in the letter text (`letters.format_rupees`) — amounts are still computed only in `rules.py`.

## 6. Open items (resolved)

These six gaps were found while designing this document. All are resolved in SPEC (changelog row of 2026-09-26, "Resolved architecture open items"):

| # | Gap | Resolution | SPEC |
|---|---|---|---|
| 1 | Retry after `analysis_partial` had no state edge | `analysis_partial → analysed` via `POST /analyse`, agent only, rules findings kept; failed retry loops on `analysis_partial` | §4, AI-06, §12 |
| 2 | Correction after analysis conflicted with §4 | Allowed from `extracted`, `analysed`, `analysis_partial`, `in_review` while no finding is approved. Proposed findings become `superseded`, `cases.analysis_run` is incremented, the case returns to `uploaded` and the gate re-runs. Unique key includes `analysis_run` | §4, §5, FR-04, FR-16, FR-17, §12 |
| 3 | Nothing triggered `→ in_review` | First `POST /findings/{id}/review`. No GET changes state. New terminal `closed_no_findings` when every finding is rejected | §4, FR-17, §12 |
| 4 | Approved informational findings could inflate the letter total | Letter total counts only headline / possibly-also types, non-null, not excluded; the rest are listed as information | FR-19 |
| 5 | Layering and `case_identity` readers had no tests | New NFR-07 and SEC-11 with §13 test rows | NFR-07, SEC-11, §13 |
| 6 | `bill-audit-rules` skill was stale | Nullable list now includes `package_match_needs_review`; `not_checked` carries the line amount (also removed from SPEC §5's nullable list) | §5, FR-15 |
