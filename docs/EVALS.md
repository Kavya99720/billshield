# BillShield — Golden-set evaluation

All bills, patients, rate tables and policies here are **SYNTHETIC**. Requirement: [SPEC.md](SPEC.md) NFR-05.

**Status: the real-LLM evaluation has not yet been run. No result, rate or interval is reported in this file.** The labels are drafts that still need an author's review.

## What is evaluated

Whether the pipeline raises the findings an author expects on a fixed set of fictional bills. The finding amounts, types and confidence labels come from deterministic code (`app/rules.py`); the LLM only narrates them (AI-05). So the evaluation mostly measures the rules and the policy search (BM25) against hand-written labels, not the model's judgement. The real LLM run additionally records whether the agent step reached `analysed` for each bill (see "Results").

## The set

10 bills in `samples/bills/`, 20 labelled findings in `evals/golden/labels.json`. Counts below are read from that file.

| Bill | Scheme | Labelled findings | What it exercises |
|---|---|---|---|
| `clean_bill.json` | PRIVATE | 0 | no overcharge expected (room rate equals the cap) |
| `messy_bill.json` | PRIVATE | 2 | vague line, same-day duplicate |
| `demo_private_bill.json` | PRIVATE | 7 | room-rent cap, proportionate deduction, rate above schedule, duplicate, excluded item, vague line |
| `demo_pmjay_package_bill.json` | PMJAY | 2 | package overcharge and an inclusion billed separately |
| `golden_cghs_rate_above_bill.json` | CGHS | 2 | rate above schedule |
| `golden_cghs_duplicate_bill.json` | CGHS | 1 | duplicate, and the same item on another day (not flagged) |
| `golden_pmjay_two_packages_bill.json` | PMJAY | 1 | package match needs review (two candidates) |
| `golden_pmjay_ot_no_code_bill.json` | PMJAY | 2 | package match needs review (no package code), rate above schedule |
| `golden_private_instruction_bill.json` | PRIVATE | 2 | injection phrase (SEC-06) on an excluded item |
| `golden_private_sparse_bill.json` | PRIVATE | 1 | optional fields missing, rate above schedule |

Every scored finding type (all of SPEC's types except `not_checked`) appears in at least one label; `tests/test_golden.py` checks this. The `samples/attack/` bills are covered by `tests/test_seed.py` and `tests/test_security.py`, not by this set.

## Labels

`evals/golden/labels.json`, plain JSON (no YAML, so no extra dependency). Each bill has `bill_file`, `scheme`, `expected` (a list of `{type, line_no, amount_paise}`) and a `status`; every label is marked `"status": "draft, needs author review"`. `line_no` is the bill's own line number and `amount_paise` is integer paise or `null`.

They were derived by hand from the bill text, `samples/references/*.csv`, the policy files and the rules in `app/rules.py`. **The pipeline was not run to produce them.** Where a label rests on a judgement the author should check first:

- `golden_private_instruction_bill.json` line 2: that the policy search returns the exclusion clause for this exact description (same wording as the demo bill's line, plus three extra words).
- `demo_private_bill.json` lines 2 and 3: the proportionate-deduction amounts follow the FR-12 formula by hand arithmetic; the existing tests assert the other five labels of that bill but not these two.
- `golden_pmjay_ot_no_code_bill.json` line 1: that "Operation Theatre" is categorised `ot` from its section header.

## How to run

CI-gating, offline, fake LLM (SPEC NFR-05, no network):

```
python -m pytest tests/test_golden.py -q
```

Real LLM (needs the Claude CLI; set `CLAUDE_BIN` or put `claude` on `PATH`):

```
python evals/run_golden.py
```

The runner refuses to start if the provider is the fake one or if no Claude binary is found. It loads the sample rate tables and policies into a **throwaway** SQLite database (never `billshield.db`), uploads each bill, runs `analyse` with the real provider, scores the findings, and writes `evals/results/golden_<UTC timestamp>.json`. That file holds finding types, line numbers, amounts, case statuses and counts only: no environment values, no bill text, no model output.

## How scoring works

- A produced finding **matches** a label when its type, the bill's `line_no` and its `amount_paise` are all equal (SPEC NFR-05, with `line_no` standing in for the database id).
- `not_checked` findings are never scored (FR-15). Every other type is.
- Findings are compared as a multiset per bill. A **missed** finding is expected but not produced (a wrong amount counts as one miss and one extra). An **extra** finding is produced but not expected.
- A bill **passes** only if nothing is missed and nothing is extra.
- **Recall** = matched / labelled, **precision** = matched / produced, both pooled over all bills. NFR-05 requires both to be at least 90%, compared on the point estimates.
- **Wilson 95% intervals** (z = 1.96) are reported for the per-bill pass rate, recall and precision. They show how uncertain the estimates are; they never change the pass/fail comparison against 90%.

## Limits

- **Small set.** 10 bills and 20 labels. With 20 labels even a perfect run has a Wilson lower bound for recall of about 84%, so a pass cannot show that 90% is reliably met.
- **Draft labels.** Written by one process, not yet reviewed by an author. A disagreement may be a wrong label as easily as a wrong finding.
- **Single run.** One pass per bill; the LLM step is not repeated, so run-to-run variation is unmeasured. The scored findings do not depend on the LLM, but the agent step can still fail.
- **Synthetic and self-made.** The bills were written alongside the rules they test, so this is a regression check of the pipeline's own behaviour, not evidence about real hospital bills.
- **Narration is not scored.** Whether the LLM's explanations are accurate or helpful is not measured here.

## Results

Not yet run.

| Run | Date (UTC) | Provider | Bills passed | Recall | Precision | Notes |
|---|---|---|---|---|---|---|
| — | — | — | not yet run | not yet run | not yet run | — |

When a run is done, add a row here by hand from the matching `evals/results/golden_*.json`, and record the labels' review status at that time.
