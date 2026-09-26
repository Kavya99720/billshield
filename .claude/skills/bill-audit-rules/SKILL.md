---
name: bill-audit-rules
description: "Use when working on app/rules.py, on any finding type, or on the overcharge total. Reference for every finding type, its confidence and total treatment, and the money and citation rules."
---

SPEC §5–6 is the source of truth. If this file and SPEC disagree, SPEC wins — fix this file.

## Finding types

| Type | Rule | Confidence | Which total (FR-16, FR-31) | SPEC ID |
|---|---|---|---|---|
| `rate_above_schedule` | Line code exactly matches a rate entry and billed rate > scheduled rate. Amount = `(billed_rate - scheduled_rate) × quantity` | `sure` | Headline (unless superseded by a package finding) | FR-25 |
| `package_overcharge` | Explicit package/procedure code matched; inclusion-list lines summed and compared to package rate, as one finding | `sure` | Headline | FR-09 |
| `package_inclusion_billed_separately` | Line inside a matched package's inclusion list billed separately; supporting evidence under the package finding | `sure` | Not added separately — its amount is already inside `package_overcharge` | FR-10 |
| `package_match_needs_review` | No package code, or multiple candidate matches | `needs_review` | "Possibly also" | FR-09 |
| `room_rent_cap_breach` | Room-rent line exceeds the policy cap (`policy_limits`), all policy types | `sure` | Headline | FR-11 |
| `estimated_proportionate_deduction` | See formula below; one synthetic private policy only | `needs_review` | **Neither** — estimate of insurer deduction, shown separately | FR-12, FR-31 |
| `possible_duplicate` | Same description + same rate + same service date more than once. Different days never flagged | `needs_review` | "Possibly also" | FR-08 |
| `possible_non_payable` | Unmatched line matches a policy exclusion clause via `search_policy`. Amount = full bill line amount | `needs_review` | "Possibly also" | FR-13 |
| `request_itemisation` | Vague line (misc/sundry/other/unitemised service charges). Informational | `needs_review` | **Neither** — shown separately | FR-14, FR-31 |
| `not_checked` | Every other unmatched line → one finding per line, `amount_paise` = that line's amount; the UI aggregates them as `N items, ₹X`. Informational | set by code | **Neither** — also excluded from golden-set metric | FR-15 |
| `suspicious_instruction_in_document` | Deterministic detector finds injection phrases (e.g. "ignore previous instructions") | set by code | **Neither** — no amount | SEC-06 |

Arithmetic (FR-07, `check_arithmetic`): `quantity × rate == amount` per line and sum of lines == bill total. There is no finding type for an arithmetic mismatch (FR-07): it is handled only by the FR-03 extraction gate (`extraction_mismatch`, no matching or findings run). Never create a finding for it.

Confidence is set **only by code** (AI-04). The LLM never emits or raises it.

## Money

- All amounts are integer paise (`int`), never floats or rupees (POLICY §2).
- All amounts are computed in `app/rules.py` only. The LLM never writes, computes or edits an amount (AI-05). Reviewers never edit amounts (FR-17).
- Only `request_itemisation`, `suspicious_instruction_in_document`, and `package_match_needs_review` when no candidate package rate is available (FR-09), may have `amount_paise = NULL` (SPEC §5). `not_checked` always carries the line amount (FR-15).

## Totals and no double counting (FR-16, FR-19, FR-31)

All totals are computed in `rules.py`, over findings of the case's current `analysis_run` only (SPEC §5). `superseded` findings (from an earlier run, FR-04) are ignored everywhere: totals, review queue, letters, MCP.

- **Headline total** ("You may be overcharged ₹X"): `sure` findings only, non-overlapping. Every paise is attributed to exactly one finding.
- **"Possibly also" total** ("Possibly also ₹Y — needs review"): sum of `possible_duplicate`, `possible_non_payable` and `package_match_needs_review` amounts. Shown as a separate line, never folded into the headline.
- **Neither total:** `estimated_proportionate_deduction`, `request_itemisation`, `not_checked` — shown separately.
- **Letter total** (FR-19): sum of `amount_paise` of approved findings whose type counts toward the headline or "possibly also" total, with a non-null amount and `excluded_from_total = false`. Approved `estimated_proportionate_deduction`, `request_itemisation`, `not_checked` and `suspicious_instruction_in_document` findings are listed in the letter as information only, never added to the total.

When a `package_overcharge` exists, the line-level findings it supersedes (its `package_inclusion_billed_separately` lines, and any `rate_above_schedule` on those same lines) are not added again. The summary card headline must equal the headline total (FR-31).

## Proportionate deduction formula (FR-12)

Only for the policy with `policy_limits.supports_proportionate_deduction = true`, when daily room rent is over the cap. Integer arithmetic only, per line:

```
payable_paise   = (amount_paise * eligible_daily_paise) // actual_daily_paise   # floor division
deduction_paise = amount_paise - payable_paise
```

- Multiply before dividing; never compute a float ratio.
- Applies only to lines whose `bill_lines.category` is `doctor_fee`, `nursing`, `ot` or `investigation`. Every other category (`room`, `medicine`, `implant`, `consumable`, `other`) and NULL (unknown) category is excluded.
- `category` is set during extraction (FR-02) from the bill's section header or item code; `rules.py` never guesses it from the description.
- Eligible daily rent comes from `room_rent_cap_per_day_paise`, or `room_rent_cap_percent_of_si × sum_insured_paise`.
- Every instance cites the formula and the source policy clause.

## Citation and traceability (FR-27)

Every finding must set:
- a non-null citation: `citation_document`, `citation_section`, `citation_version`, and either `citation_chunk` (verbatim policy text, never a paraphrase) or a `rate_entry_id`;
- `bill_line_id` or `rate_entry_id` (the DB CHECK enforces at least one).

Unique `(case_id, bill_line_id, type)` — never emit two findings of the same type on the same line.
