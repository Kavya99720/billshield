# ADR 0003: Claude CLI behind a single LLM wrapper (Pro plan now, API later)

**Status:** Accepted, 2026-09-26
**Requirements:** AI-01, AI-02, AI-03, SEC-03, SEC-04, SEC-07, SEC-08, NFR-01, NFR-02, NFR-05; DECISIONS.md #6

## Context
The PoC runs on a Claude Pro plan through the Claude Code CLI; there is no API key yet. Later the project should move to the Anthropic API with no change outside one module. Meanwhile, tests must run offline against a fake (NFR-02), and every outbound call must pass the PHI guard (SEC-03). If each caller (agent, extraction fallback, eval runner) talked to a provider directly, the guard, the tagging and the schema checks would be copied everywhere and would drift apart.

## Decision
1. `app/llm.py` is the only module that talks to a model (AI-01). It exposes one call, roughly `complete(system, messages, schema) -> dict`, and hides the provider behind a small interface:
   - `ClaudeCliProvider` (default now): runs the `claude` binary (`CLAUDE_BIN`) as a subprocess in non-interactive print mode with JSON output, model from `LLM_MODEL`, with **tools disabled** and a **neutral temp working directory**, so the CLI cannot read or edit the repo. The exact CLI flags are pinned and verified when `llm.py` is built.
   - `FakeProvider`: returns scripted JSON for tests and the CI golden test (NFR-02, NFR-05).
   - `ApiProvider` (later): see Consequences for the dependency rule.
2. These run in the wrapper above the provider, the same for every provider: payload tagging (`<bill_data>`, `<policy_text>`) with a data-only system prompt (SEC-04), the outbound guard scan (SEC-03, `phi_guard_blocked`), a 120 s timeout with one retry and backoff (AI-02), strict JSON schema validation (AI-03), and error logging with `case_id` + `error_code` only (SEC-07).
3. The provider is chosen by environment variable (`.env` via `python-dotenv`, SEC-08). Tests force `FakeProvider`, and an NFR-02 test asserts no real provider is constructed during the test run.

## Alternatives considered
- **Anthropic API now.** Needs a paid key and budget not available for the PoC. Deferred, not rejected.
- **Calling the CLI or an SDK directly from `agent.py` / `extract.py`.** Rejected: it breaks AI-01, duplicates the guard, and would let a new caller skip it.
- **Using the CLI's own agent loop and tools.** Rejected: the agent's six tools, `MAX_STEPS`, hooks and propose-only rule (AI-07–AI-11, SEC-05) must be enforced by our code, not by an external agent with file access.

## Consequences
- Swapping to the API touches `llm.py` only, plus config.
- **Dependency rule:** the `anthropic` SDK is **not** pre-approved (NFR-01). A future `ApiProvider` either calls the Messages API with `httpx` (already approved) or waits for explicit approval of the SDK.
- A subprocess per call adds latency, and the CLI's JSON envelope must be unwrapped and validated. Fine for the demo; the NFR-04 timing test uses the fake provider.
- The CLI runs under the developer's own login, so everything it sends leaves the machine. The outbound guard is therefore the last PHI barrier and is tested directly (SEC-03). Synthetic-only data (POLICY §1) is the backstop.
- Real-LLM behaviour is measured only by `evals/run_golden.py` (NFR-05), never in CI.
