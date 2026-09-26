# ADR 0002: Exact rate lookup; BM25 retrieval for policy clauses only

**Status:** Accepted, 2026-09-26
**Requirements:** FR-05, FR-06, FR-09, FR-13, FR-15, FR-26, FR-27, NFR-01, NFR-05; DECISIONS.md #8

## Context
BillShield matches bills against two very different kinds of reference data:
- **Rate tables** (PMJAY / CGHS / private) are structured: a code, a name, an amount in paise and an inclusion list. A wrong match here produces a wrong overcharge amount with `sure` confidence.
- **Policy documents** are prose: exclusions, room-rent caps and sub-limit clauses. Relevant text has to be found by wording, and whatever is cited must be the verbatim clause.

Stakes differ too. Rate matches feed the headline total, while policy matches feed only `needs_review` findings.

## Decision
1. **Rates: exact structured lookup by code** (`rag.lookup_rate(table, code, date)`) against the rate table for the case's scheme and dates. There is no fuzzy, substring or embedding match (FR-05).
2. **Policy clauses: BM25** over `policy_chunks`, filtered by the case's `policy_id` and `scheme`, and restricted to the version whose effective dates cover the admission date (FR-06). Chunks are built at load time (FR-26) and cited verbatim (FR-27).
3. BM25 is written by hand in `app/rag.py`, as a short pure-Python scorer. It needs no new dependency (NFR-01).
4. A line with no exact code match is never guessed at. It becomes `package_match_needs_review` (FR-09), `possible_non_payable` via a policy match (FR-13), `request_itemisation` (FR-14) or `not_checked` (FR-15).

## Alternatives considered
- **Embeddings or a vector DB for rates.** Rejected: it adds a dependency and a model, it is non-deterministic across versions, and a "nearest" rate is a wrong rate that would be labelled `sure`.
- **Fuzzy or substring matching on rate names.** Rejected: high false-positive risk on money, and the matches are hard to explain in a citation.
- **Embeddings for policy clauses.** Better recall on paraphrases. Deferred: it needs a new dependency and an embedding model (either a network call or a local model), and makes tests harder to keep offline and deterministic (NFR-02). BM25 is deterministic and good enough for synthetic policies.
- **Asking the LLM to find the clause.** Rejected: the LLM could paraphrase or invent a citation, and full policy text would travel to the LLM unnecessarily.

## Consequences
- Rate findings are fully explainable: `citation_section = rate_entries.code`, and table name and version are recorded.
- Bills with missing or non-standard codes produce more `needs_review` and `not_checked` findings. That is the intended trade: recall is lower, and no amount is ever made up.
- BM25 misses synonyms ("room charges" vs "accommodation"). The golden set measures this (NFR-05). If recall falls short, the fix is better chunking or query expansion in `rag.py` before any move to embeddings, and embeddings would need dependency approval.
- Policy versioning by effective date means that loading a new policy version never changes the analysis of an older admission.
