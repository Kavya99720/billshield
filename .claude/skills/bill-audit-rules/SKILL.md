---
name: bill-audit-rules
description: "Use when working on app/rules.py, on any finding type, or on the overcharge total. Reference for every finding type, its confidence and total treatment, and the money and citation rules."
---

SPEC §5–6 is the source of truth. If this file and SPEC disagree, SPEC wins — fix this file.

## Finding types

| Type | Rule | Confidence | Counts toward overcharge total | SPEC ID |
|---|---|---|---|---|
| `rate_above_schedule` | Line code exactly matches a rate entry and billed rate > scheduled rate. Amount = `(billed_rate - scheduled_rate) × quantity` | `sure` | Yes (unless superseded by a package finding, FR-16) | FR-25 |
| `package_overcharge` | Explicit package/procedure code matched; inclusion-list lines summed and compared to package rate, as one finding | `sure` | Yes | FR-09 |
| `package_inclusion_billed_separately` | Line inside a matched package's inclusion list billed separately; supporting evidence under the package finding | `sure` | No separately — its amount is already inside `package_overcharge` (FR-16) | FR-10 |
| `package_match_needs_review` | No package code, or multiple candidate matches | `needs_review` | SPEC does not state — ask before counting | FR-09 |
| `room_rent_cap_breach` | Room-rent line exceeds the policy cap (`policy_limits`), all policy types | `sure` | Yes | FR-11 |
| `estimated_proportionate_deduction` | See formula below; one synthetic private policy only | `needs_review` | **No** — estimate of insurer deduction, shown separately | FR-12, FR-31 |
| `possible_duplicate` | Same description + same rate + same service date more than once. Different days never flagged | `needs_review` | SPEC does not state — ask before counting | FR-08 |
| `possible_non_payable` | Unmatched line matches a policy exclusion clause via `search_policy`. Amount = full bill line amount | `needs_review` | SPEC does not state (DECISIONS #5 says excluded) — ask before counting | FR-13 |
| `request_itemisation` | Vague line (misc/sundry/other/unitemised service charges). Informational | `needs_review` | **No** — shown separately | FR-14, FR-31 |
| `not_checked` | Every other unmatched line: `N items, ₹X`. Informational | set by code | **No** — also excluded from golden-set metric | FR-15 |
| `suspicious_instruction_in_document` | Deterministic detector finds injection phrases (e.g. "ignore previous instructions") | set by code | **No** — no amount | SEC-06 |

Arithmetic (FR-07, `check_arithmetic`): `quantity × rate == amount` per line and sum of lines == bill total. SPEC names no finding type for it; a mismatch is handled by the FR-03 extraction gate (`extraction_mismatch`, no findings run). Do not invent a type.

Confidence is set **only by code** (AI-04). The LLM never emits or raises it.

## Money

- All amounts are integer paise (`int`), never floats or rupees (POLICY §2).
- All amounts are computed in `app/rules.py` only. The LLM never writes, computes or edits an amount (AI-05). Reviewers never edit amounts (FR-17).
- Only `request_itemisation`, `not_checked` and `suspicious_instruction_in_document` may have `amount_paise = NULL` (SPEC §5).

## No double counting (FR-16)

The overcharge total is computed in `rules.py` from non-overlapping findings only. Every paise is attributed to exactly one finding. When a `package_overcharge` exists, the line-level findings it supersedes (its `package_inclusion_billed_separately` lines, and any `rate_above_schedule` on those same lines) are not added again. The summary card figure must equal this total (FR-31).

## Proportionate deduction formula (FR-12, DECISIONS #4)

Only for the policy with `policy_limits.supports_proportionate_deduction = true`, when daily room rent is over the cap:

```
ratio = eligible_daily_room_rent / actual_daily_room_rent
estimated_deduction(line) = line.amount_paise - line.amount_paise × ratio
```

- Applies to doctor fees, nursing, OT and investigations lines only — **never medicines or implants**.
- Eligible daily rent comes from `room_rent_cap_per_day_paise`, or `room_rent_cap_percent_of_si × sum_insured_paise`.
- Every instance cites the formula and the source policy clause.
- SPEC does not fix the integer rounding rule or how lines are classified into those categories. Document the choice in the `rules.py` docstring and confirm it with the user before implementing — do not guess silently.

## Citation and traceability (FR-27)

Every finding must set:
- a non-null citation: `citation_document`, `citation_section`, `citation_version`, and either `citation_chunk` (verbatim policy text, never a paraphrase) or a `rate_entry_id`;
- `bill_line_id` or `rate_entry_id` (the DB CHECK enforces at least one).

Unique `(case_id, bill_line_id, type)` — never emit two findings of the same type on the same line.
