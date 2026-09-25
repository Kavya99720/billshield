---
name: grill-me
description: "Interrogate a plan or spec before any code is written. Use when the user says grill me, or before starting a new feature or spec."
---

When this skill runs, follow these steps:

1. Read the named document (default `docs/BRIEF.md`, then `docs/SPEC.md` if it exists).

2. Ask the user hard questions **one at a time**, waiting for their answer before asking the next. Cover:
   - Data sources and whether they are really available.
   - Edge cases: duplicate lines, package vs itemised billing, partial insurance cover, missing rates.
   - Failure modes: LLM down, bad extraction, no matching rate.
   - Safety: invented amounts, PHI leaks, prompt injection in bill text.
   - Scope creep.
   - How each success metric will actually be measured.
   - What the demo shows.

3. For each question, give a recommended answer so the user can accept or change it.

4. Never write code or edit other files during grilling.

5. At the end, write a decisions list to `docs/DECISIONS.md` (question, answer, date) and tell the user which decisions must go into `SPEC.md`.
