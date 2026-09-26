# ADR 0001: Money as integer paise; the LLM never writes amounts

**Status:** Accepted, 2026-09-26
**Requirements:** SPEC §5, FR-12, FR-16, FR-19, FR-25, FR-27, AI-04, AI-05; POLICY §2

## Context
BillShield's output is a figure a patient may put in a dispute letter: "you may be overcharged ₹X". That figure has to be exact, reproducible and traceable to a bill line or a rate entry. Two things threaten it:
- **Floating-point money.** Rupee floats accumulate rounding error in sums and ratios. The FR-12 proportionate deduction is exactly the kind of ratio that drifts.
- **LLM-generated numbers.** A language model can invent, mis-copy or "helpfully" round an amount. A wrong amount in a dispute letter is the worst failure this system can have.

## Decision
1. Every monetary value is an integer number of paise: Python `int`, and a SQLite column with `CHECK (amount_paise >= 0)` and `CHECK (typeof(amount_paise) = 'integer')`.
2. Every amount and every total is computed in `app/rules.py` and nowhere else. Ratios multiply before dividing and use floor division (FR-12).
3. The LLM narrates only. The `submit_findings` schema has no amount, confidence or status field, so the agent attaches `explanation` text to finding IDs that `rules.py` already created. Malformed or extra fields fail the AI-03 schema check.
4. Every finding amount references a `bill_line_id` or `rate_entry_id`, enforced by a DB CHECK and a test (FR-27).
5. Reviewers cannot edit amounts. An amount changes only through a line correction, which starts a new analysis run (FR-04, FR-17).
6. Paise become `₹` only in the UI and the letter renderer.

## Alternatives considered
- **`Decimal` rupees.** Exact, but SQLite has no native decimal type (it would be stored as text or real), and mixing `Decimal` with `int` invites accidental float conversion. Integer paise is simpler and exact.
- **Float rupees.** Rejected: rounding error in money that ends up in a letter.
- **LLM computes amounts, code verifies.** Rejected: verification needs the deterministic computation anyway, so the LLM adds only risk. A "verified" LLM number also blurs responsibility for the figure.

## Consequences
- Totals are reproducible and the golden-set check can compare exact paise (NFR-05).
- FR-12 floor division can leave the deduction up to 1 paise per line higher than exact rational arithmetic would. This is accepted and documented in the formula.
- LLM failure never changes any amount. Rules findings exist before the agent runs, so `analysis_partial` still shows correct totals (AI-02, AI-06).
- Every new finding type needs its amount formula written in `rules.py` and in SPEC before it can exist.
