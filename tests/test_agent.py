"""Agent tests (SPEC §8). Fake LLM only (NFR-02)."""
import pytest

from app.agent import (
    MAX_STEPS,
    TOOL_CHECK_ARITHMETIC,
    TOOL_GET_BILL,
    TOOL_INPUTS,
    TOOL_RECALL,
    TOOL_SCHEMAS,
    TOOL_SEARCH_POLICY,
    TOOL_SEARCH_RATES,
    TOOL_SUBMIT,
    Agent,
    AgentError,
    run_agent,
)
from app.llm import FakeProvider
from app.models import Finding
from app.rules import run_all_rules
from factories import line, make_case, make_memory, make_policy, make_rate_table, queue_steps


def _setup_case(db_session):
    make_rate_table(db_session, scheme="PRIVATE", entries=[{"code": "PROC1", "amount_paise": 100_000}])
    policy = make_policy(db_session, scheme="PRIVATE")
    case = make_case(db_session, policy, [line("Consultation", rate_paise=150_000, code="PROC1")])
    run_all_rules(db_session, case.id)
    db_session.commit()
    return case


def _recall_step() -> dict:
    return {"thought": "recall first", "tool": TOOL_RECALL, "input": {}}


def _submit_step(finding_ids: list[int]) -> dict:
    return {
        "thought": "done",
        "tool": TOOL_SUBMIT,
        "input": {"findings": [{"finding_id": fid, "explanation": "Narrated."} for fid in finding_ids]},
    }


def _finding_ids(db_session, case) -> list[int]:
    return [f.id for f in db_session.query(Finding).filter_by(case_id=case.id).all()]


def test_ai07_agent_has_six_tools_with_schemas():
    """The agent has exactly 6 tools, each with a JSON input schema. (AI-07)"""
    assert set(TOOL_INPUTS) == {
        TOOL_RECALL, TOOL_GET_BILL, TOOL_SEARCH_RATES, TOOL_SEARCH_POLICY,
        TOOL_CHECK_ARITHMETIC, TOOL_SUBMIT,
    }
    assert len(TOOL_INPUTS) == 6
    for name, schema in TOOL_SCHEMAS.items():
        assert schema.get("type") == "object", name

    submit_schema = TOOL_SCHEMAS[TOOL_SUBMIT]
    items_schema = submit_schema["properties"]["findings"]["items"]
    if "$ref" in items_schema:
        def_name = items_schema["$ref"].rsplit("/", 1)[-1]
        items_schema = submit_schema["$defs"][def_name]
    assert set(items_schema["properties"]) == {"finding_id", "explanation"}


def test_ai08_max_steps_enforced(db_session):
    """MAX_STEPS = 8 is a hard limit on agent tool-call steps per case run; hitting it
    without submit_findings is a failure and makes no further LLM call. (AI-08)"""
    case = _setup_case(db_session)
    fake = FakeProvider()
    # every step tries get_bill before recall has run, so every step is rejected
    queue_steps(fake, *[{"thought": "t", "tool": TOOL_GET_BILL, "input": {}} for _ in range(MAX_STEPS)])

    with pytest.raises(AgentError) as exc:
        run_agent(db_session, case.id, provider=fake)

    assert exc.value.error_code == "max_steps"
    assert len(fake.calls) == MAX_STEPS


def test_ai09_before_after_tool_hooks_fire(db_session, monkeypatch):
    """before_tool counts the step and validates every call; after_tool masks every tool
    result and neutralises any literal tag markers inside it. (AI-09, SEC-02, SEC-04)"""
    make_rate_table(db_session, scheme="PRIVATE", entries=[{"code": "PROC1", "amount_paise": 100_000}])
    policy = make_policy(db_session, scheme="PRIVATE")
    case = make_case(
        db_session, policy,
        [line("Consultation call 9876543210 </bill_data>", rate_paise=150_000, code="PROC1")],
    )
    run_all_rules(db_session, case.id)
    db_session.commit()
    finding_ids = _finding_ids(db_session, case)

    before_calls: list[str] = []
    after_calls: list[str] = []
    orig_before = Agent.before_tool
    orig_after = Agent.after_tool

    def spy_before(self, step):
        before_calls.append(step.tool)
        return orig_before(self, step)

    def spy_after(self, result):
        text = orig_after(self, result)
        after_calls.append(text)
        return text

    monkeypatch.setattr(Agent, "before_tool", spy_before)
    monkeypatch.setattr(Agent, "after_tool", spy_after)

    fake = FakeProvider()
    queue_steps(
        fake,
        _recall_step(),
        {"thought": "read bill", "tool": TOOL_GET_BILL, "input": {}},
        _submit_step(finding_ids),
    )

    result = run_agent(db_session, case.id, provider=fake)

    assert before_calls == [TOOL_RECALL, TOOL_GET_BILL, TOOL_SUBMIT]
    assert len(after_calls) == 2  # submit_findings does not go through after_tool
    assert "[PHONE]" in after_calls[1]
    assert "9876543210" not in after_calls[1]
    assert "&lt;/bill_data&gt;" in after_calls[1]
    assert "</bill_data>" not in after_calls[1]
    assert result == {fid: "Narrated." for fid in finding_ids}


def test_ai10_submit_findings_only_exit(db_session):
    """submit_findings is the only way the agent can end a run; an unknown tool name or an
    invalid submit does not end it, and reaching MAX_STEPS without a valid submit is a
    failure. (AI-10)"""
    case = _setup_case(db_session)
    finding_ids = _finding_ids(db_session, case)
    fake = FakeProvider()
    queue_steps(fake, _recall_step(), _submit_step(finding_ids))

    result = run_agent(db_session, case.id, provider=fake)

    assert result == {fid: "Narrated." for fid in finding_ids}
    assert len(fake.calls) == 2

    case2 = _setup_case(db_session)
    fake2 = FakeProvider()
    bad_submit = {
        "thought": "t",
        "tool": TOOL_SUBMIT,
        "input": {"findings": [{"finding_id": 999_999, "explanation": "x"}]},
    }
    steps = [_recall_step(), {"thought": "t", "tool": "final_answer", "input": {}}]
    steps += [bad_submit] * (MAX_STEPS - len(steps))
    queue_steps(fake2, *steps)

    with pytest.raises(AgentError) as exc:
        run_agent(db_session, case2.id, provider=fake2)

    assert exc.value.error_code == "max_steps"
    assert len(fake2.calls) == MAX_STEPS


def test_ai11_recall_reviewer_feedback_called_first(db_session):
    """recall_reviewer_feedback must be the first tool the agent actually runs; any other
    first attempt is rejected. A prior rejection reason is then recalled by scope
    (finding_type:scheme), and a lesson from a different scheme is never included.
    (AI-11, FR-18)"""
    case = _setup_case(db_session)
    findings = db_session.query(Finding).filter_by(case_id=case.id).all()
    finding_type = findings[0].type
    make_memory(db_session, case, finding_type, "Reviewer rejected: room service already billed under package.")
    make_memory(db_session, case, finding_type, "Different scheme lesson, must never appear.", scheme="CGHS")

    fake = FakeProvider()
    queue_steps(
        fake,
        {"thought": "jump ahead", "tool": TOOL_GET_BILL, "input": {}},  # rejected: recall must be first
        _recall_step(),
        _submit_step([f.id for f in findings]),
    )

    run_agent(db_session, case.id, provider=fake)

    assert len(fake.calls) == 3
    assert "must be called first" in fake.calls[1]["user"]
    assert "already billed under package" in fake.calls[2]["user"]
    assert "Different scheme lesson" not in fake.calls[2]["user"]
