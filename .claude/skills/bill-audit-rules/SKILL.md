---
name: bill-audit-rules
description: "Use when working on app/rules.py, on any finding type, or on the overcharge total. Reference for every finding type, its confidence and total treatment, and the money and citation rules."
---

SPEC §5–6 is the source of truth. If this file and SPEC disagree, SPEC wins — fix this file.

## Finding types

| Type | Rule | Confidence | Which total (FR-16, FR-31) | SPEC ID |
|---|---|---|---|---|
| `rate_above_schedule` | Line code exactly matches a rate entry (on `admission_date`) and billed rate > scheduled rate. Amount = `(billed_rate - scheduled_rate) × quantity` | `sure` | Headline, unless it sits on a matched package's procedure/inclusion line (then `excluded_from_total`) | FR-25, FR-10 |
| `package_overcharge` | Package matched (see "Package matching"); procedure line + inclusion lines summed and compared to the package rate, as one finding, only when the sum exceeds the rate | `sure` | Headline | FR-09 |
| `package_inclusion_billed_separately` | Line whose description contains an inclusion pattern of the matched package. Amount = line amount, `rate_entry_id` = the package | `sure` | Never: always `excluded_from_total`, its amount is already inside `package_overcharge` | FR-10 |
| `package_match_needs_review` | Multiple candidate package codes (`"candidates: <codes>"`, on the lowest `line_no` candidate), or no candidates plus an `ot` line with NULL code (`"no package code"`). Amount always NULL | `needs_review` | "Possibly also" (contributes 0 while its amount is NULL) | FR-09 |
| `room_rent_cap_breach` | `category='room'` line whose `rate_paise` exceeds the eligible daily cap, all policy types | `sure` | Headline | FR-11 |
| `estimated_proportionate_deduction` | See formula below; only the policy with `supports_proportionate_deduction` | `needs_review` | **Neither**: estimate of an insurer deduction, shown separately | FR-12, FR-31 |
| `possible_duplicate` | Same description + same rate + same service date more than once → one finding per occurrence after the first. Different days are never flagged | `needs_review` | "Possibly also" | FR-08 |
| `possible_non_payable` | Unmatched line's `search_policy` hit is an exclusion clause (`exclu\|not payable\|non-payable\|not covered`). Amount = full line amount | `needs_review` | "Possibly also" | FR-13 |
| `request_itemisation` | Vague line (closed pattern list in FR-14). Amount = line amount. Informational | `needs_review` | **Neither**: shown separately | FR-14, FR-31 |
| `not_checked` | Every other unmatched line → one finding per line, amount = the line amount; the UI aggregates them as `N items, ₹X`. Informational | `needs_review` | **Neither**, and also excluded from the golden-set metric | FR-15, AI-04 |
| `suspicious_instruction_in_document` | Appendix A pattern in a bill line description, or in a policy chunk retrieved for that line during FR-13. At most one per line (a description hit wins). Amount NULL | `needs_review` | **Neither** | SEC-06, AI-04 |

Arithmetic (FR-07, `check_arithmetic`): `quantity × rate == amount` per line, and sum of lines == bill total (tolerance ≤100 paise). There is no finding type for an arithmetic mismatch (FR-07). It is handled only by the FR-03 extraction gate (`extraction_mismatch`, no matching or findings run). Never create a finding for it.

Confidence is set **only by code** (AI-04). The LLM never emits or raises it.

## Package matching (FR-09)

- A package entry is a rate entry with a non-empty `inclusions` list. All lookups use `cases.admission_date`.
- `cases.package_code` set and resolving to a package entry → matched. The procedure line is the line carrying that code, if any.
- Otherwise the candidates are the lines whose `code` resolves to a package entry. One candidate → matched. Several → `package_match_needs_review`.
- No candidates, plus an `ot` line with NULL code → `package_match_needs_review` ("no package code"). Otherwise, no package finding.
- Inclusion patterns match line descriptions as case-insensitive substrings. There is never a fuzzy match on rate names.

## Unmatched lines (FR-13, FR-14, FR-15)

A line is **matched** when its code resolves to a rate entry, when it is a matched package's procedure or inclusion line, or when it is a room line checked under FR-11. Unmatched lines are checked in order: FR-14 vague → FR-13 exclusion → FR-15 `not_checked`. The FR-13 query is the description minus generic billing words (`charge(s) fee(s) service(s) bill amount per day unit nos rs inr`), with k = 3.

## Money

- All amounts are integer paise (`int`), never floats or rupees (POLICY §2).
- All amounts are computed in `app/rules.py` only. The LLM never writes, computes or edits an amount (AI-05). Reviewers never edit amounts (FR-17).
- Only `request_itemisation`, `suspicious_instruction_in_document` and `package_match_needs_review` may have `amount_paise = NULL` (SPEC §5). In practice, `suspicious_*` and `package_match_needs_review` are always NULL, and `request_itemisation` carries the line amount. `not_checked` always carries the line amount (FR-15).

## Totals and no double counting (FR-16, FR-19, FR-31)

All totals are computed in `rules.py`, over findings of the case's current `analysis_run` only (SPEC §5). `superseded` findings (from an earlier run, FR-04) are ignored everywhere: totals, review queue, letters and MCP.

- **Headline total** ("You may be overcharged ₹X"): `sure` findings with `excluded_from_total = false`, non-overlapping. Every paise is attributed to exactly one finding.
- **"Possibly also" total** ("Possibly also ₹Y — needs review"): the sum of non-null `possible_duplicate`, `possible_non_payable` and `package_match_needs_review` amounts. It is shown as a separate line and never folded into the headline.
- **Neither total:** `estimated_proportionate_deduction`, `request_itemisation`, `not_checked` and `suspicious_instruction_in_document`. They are shown separately and stored with `excluded_from_total = true`.
- **Letter total** (FR-19): the sum of `amount_paise` of approved findings whose type counts toward the headline or "possibly also" total, with a non-null amount and `excluded_from_total = false`. Approved neither-total findings are listed in the letter as information only, never added to the total.

Once a package is matched, whether or not a `package_overcharge` is raised, its `package_inclusion_billed_separately` findings and any `rate_above_schedule` on the procedure or inclusion lines get `excluded_from_total = true`. The summary card headline must equal the headline total (FR-31).

## Room-rent cap and proportionate deduction (FR-11, FR-12)

- Room line = `category = 'room'`, billed daily rent = `rate_paise`, quantity = nights. With no `policy_limits` row, neither FR-11 nor FR-12 runs.
- Eligible daily cap = `room_rent_cap_per_day_paise`, or `sum_insured_paise * room_rent_cap_percent_of_si // 100`.
- FR-12 runs only for the policy with `supports_proportionate_deduction = true`, when `actual_daily_paise = sum(room amounts) // sum(room nights)` exceeds the eligible cap. Integer arithmetic only, per line:

```
payable_paise   = (amount_paise * eligible_daily_paise) // actual_daily_paise   # floor division
deduction_paise = amount_paise - payable_paise
```

- Multiply before dividing; never compute a float ratio. One finding per eligible line with `deduction_paise > 0`.
- Applies only to lines whose `bill_lines.category` is `doctor_fee`, `nursing`, `ot` or `investigation`. Every other category (`room`, `medicine`, `implant`, `consumable`, `other`) and NULL (unknown) category is excluded.
- `category` is set during extraction (FR-02) from the bill's section header or item code; `rules.py` never guesses it from the description.

## Citation and traceability (FR-27)

Every finding must set:
- a non-null citation: `citation_document`, `citation_section`, `citation_version`, and either `citation_chunk` (verbatim text, never a paraphrase) or a `rate_entry_id`;
- `bill_line_id` or `rate_entry_id` (the DB CHECK enforces at least one).

| Finding | document / section / version / chunk |
|---|---|
| Rate-derived (`rate_above_schedule`, `package_overcharge`, `package_inclusion_billed_separately`) | `rate_tables.name` / `rate_entries.code` / `rate_tables.version` / NULL, with `rate_entry_id` set |
| `package_match_needs_review` | rate table `name` / `"candidates: <codes>"` or `"no package code"` / table `version` / NULL |
| `possible_non_payable` | policy `title` / chunk `section` / policy `version` / the verbatim exclusion chunk |
| `room_rent_cap_breach`, `estimated_proportionate_deduction` | top `search_policy("room rent cap")` hit, or the fallback `title` / `"policy_limits"` / `version` / `"room rent cap: <N> paise/day"`. FR-12 appends `" \| FR-12 payable = amount*<eligible>//<actual>"` to the section |
| Rule-derived (`possible_duplicate`, `request_itemisation`, `not_checked`, bill-line `suspicious_*`) | `"BillShield rules"` / requirement ID (`"SEC-06 Appendix A"` for SEC-06) / `"2026-09-26"` / the verbatim requirement sentence (for SEC-06, the matched pattern). Never bill text |
| Retrieved-chunk `suspicious_*` | policy `title` / chunk `section` / policy `version` / the verbatim chunk |

Unique `(case_id, analysis_run, bill_line_id, type)`: never emit two findings of the same type on the same line in one run.
