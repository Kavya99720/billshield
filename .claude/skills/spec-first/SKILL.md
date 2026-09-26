---
name: spec-first
description: "Use before implementing any feature, fix or behaviour change in BillShield code. Ties the work to a requirement ID in docs/SPEC.md and its exact test name before any code is written."
---

When this skill runs, follow these steps in order:

1. **Find the requirement.** Search `docs/SPEC.md` (§6 FR, §7–8 AI, §10 SEC, §11 NFR) for the requirement ID(s) the work implements. Quote the requirement text back to the user.

2. **No ID? Stop.** If no requirement covers the work, or the request conflicts with SPEC or `docs/POLICY.md`, do not implement it. Instead propose a SPEC change:
   - the requirement to add or amend, with its new ID and exact wording;
   - the test name to add to the §13 traceability matrix;
   - a §15 changelog row (`| YYYY-MM-DD | <change> |`).
   Implement only after the user approves and the SPEC change is committed.

3. **Plan the touch list.** List:
   - every file to create or edit (layout is in `CLAUDE.md`);
   - the exact test ID from SPEC §13 for each requirement (e.g. `tests/test_functional.py::test_fr25_rate_above_schedule_amount`).
   If the plan touches more than 2 files, show it in plan mode first (CLAUDE.md workflow).

4. **Implement only what the requirement says.** No extra endpoints, tables, fields or finding types that are not in SPEC. No speculative options. Follow the non-negotiables in `CLAUDE.md` and `docs/POLICY.md` (paise, code-set confidence, `app/llm.py` only, masking).

5. **Cite the ID everywhere:**
   - docstrings of functions/classes that implement it: `"""... (FR-25)"""`;
   - the test name exactly as in SPEC §13;
   - the commit message: `feat: rate-above-schedule finding (FR-25)`.

6. Before committing, run the `release-check` skill.
