"""AI wrapper tests (SPEC §7). Fake LLM only (NFR-02)."""
import pytest
from pydantic import BaseModel

from app.llm import AI_INVALID_OUTPUT, AI_UNAVAILABLE, FakeProvider, LLMError, call_llm


class _Out(BaseModel):
    summary: str


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch):
    monkeypatch.setattr("app.llm.RETRY_BACKOFF_SECONDS", 0)


def test_ai01_llm_wrapper_single_entrypoint():
    """call_llm is the one path to a provider; swapping providers is a single argument. (AI-01)"""
    fake = FakeProvider()
    fake.queue('{"summary": "ok"}')

    result = call_llm(
        system="Narrate findings.",
        user_parts={"bill_data": "Paracetamol 500mg x10"},
        identity=None,
        schema_model=_Out,
        provider=fake,
    )

    assert result == _Out(summary="ok")
    assert len(fake.calls) == 1
    assert fake.calls[0]["timeout_s"] == 120


def test_ai02_timeout_one_retry_then_analysis_partial():
    """120s timeout, one retry with backoff, then hard-fail. (AI-02)

    This covers only the llm-level slice: exactly 2 provider calls, then LLMError.
    The case-status/503 side of AI-02/AI-06 belongs to app/agent.py and app/routes.py,
    neither of which exists yet; extend this test when they do, without renaming it.
    """
    fake = FakeProvider()
    fake.time_out()
    fake.time_out()

    with pytest.raises(LLMError) as exc:
        call_llm(
            system="Narrate findings.",
            user_parts={"bill_data": "Paracetamol 500mg x10"},
            identity=None,
            schema_model=_Out,
            provider=fake,
        )

    assert exc.value.error_code == AI_UNAVAILABLE
    assert len(fake.calls) == 2


def test_ai03_llm_output_schema_enforced():
    """Malformed or schema-violating output is a failure under AI-02. (AI-03)"""
    # invalid JSON, twice
    fake = FakeProvider()
    fake.queue("not json {")
    fake.queue("not json {")
    with pytest.raises(LLMError) as exc:
        call_llm("sys", {"bill_data": "x"}, None, _Out, provider=fake)
    assert exc.value.error_code == AI_INVALID_OUTPUT
    assert len(fake.calls) == 2

    # valid JSON, wrong shape, twice
    fake = FakeProvider()
    fake.queue('{"summary": ["not", "a", "string"]}')
    fake.queue('{"summary": ["not", "a", "string"]}')
    with pytest.raises(LLMError) as exc:
        call_llm("sys", {"bill_data": "x"}, None, _Out, provider=fake)
    assert exc.value.error_code == AI_INVALID_OUTPUT
    assert len(fake.calls) == 2

    # fenced valid JSON after one bad attempt succeeds on retry
    fake = FakeProvider()
    fake.queue("not json {")
    fake.queue('```json\n{"summary": "ok"}\n```')
    result = call_llm("sys", {"bill_data": "x"}, None, _Out, provider=fake)
    assert result == _Out(summary="ok")
    assert len(fake.calls) == 2
