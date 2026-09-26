---
name: release-check
description: "Use before any commit that finishes a requirement, and before a demo. Runs the BillShield release checklist and reports pass/fail per item."
---

Run every check below, then report a table: `| # | Check | PASS/FAIL | Evidence |`. Do not commit or call the demo ready while any item fails — say what failed and how to fix it.

1. **Tests green.** Run `.venv/Scripts/python.exe -m pytest -q`. PASS only if exit code is 0 with no errors. Quote the summary line.

2. **Requirement test exists.** For each requirement ID in the change, the test exists with the exact name from SPEC §13 (e.g. `tests/test_functional.py::test_fr25_rate_above_schedule_amount`) and it ran in step 1. Before a demo, check all §13 test IDs.

3. **No PHI** in logs, error messages, API error bodies, audit `old_value`/`new_value`, MCP output or test fixtures (POLICY §5, SEC-07, FR-28). Grep the diff for names, UHID, phone, Aadhaar, email and address patterns. Fixtures and sample data must be SYNTHETIC with a SYNTHETIC header (POLICY §1).

4. **No floats for money.** Grep the diff for `float`, `Decimal`, `/ 100`, `round(` and rupee values near `amount`/`rate`/`paise`. All money is `int` paise (POLICY §2).

5. **No new dependency outside NFR-01.** Every import and every line of `requirements.txt` is in the NFR-01 stack or its pre-approved list. Anything else → FAIL and ask the owner.

6. **Docs updated.** If behaviour changed, SPEC is updated with a §15 changelog row; POLICY and CLAUDE.md still agree with SPEC. Docstrings, test names and the commit message cite the requirement ID.

7. **Clean tree.** After committing, `git status` is clean, and no `.env`, `*.db` or `.venv/` file is staged or committed (SEC-08).
