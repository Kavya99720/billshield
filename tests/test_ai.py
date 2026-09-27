"""AI wrapper tests (SPEC §7). Fake LLM only (NFR-02)."""
import pytest
from pydantic import BaseModel

from app import services
from app.agent import MAX_STEPS, TOOL_RECALL, TOOL_SUBMIT, AgentError, run_agent
from app.llm import (
    AI_INVALID_OUTPUT,
    AI_UNAVAILABLE,
    PHI_GUARD_BLOCKED,
    FakeProvider,
    LLMError,
    call_llm,
)
from app.models import CaseIdentity, Finding
from app.rules import current_findings, run_all_rules
from conftest import actor_headers, api_headers
from factories import (
    line,
    make_case,
    make_policy,
    make_rate_table,
    queue_steps,
    recall_step,
    submit_step,
    svc_case,
)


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


def test_ai02_timeout_one_retry_then_analysis_partial(db_session):
    """120s timeout, one retry with backoff, then hard-fail. (AI-02)

    The llm-level slice: exactly 2 provider calls, then LLMError. Plus the case-status/503
    side of AI-02/AI-06: services.analyse commits the rules findings first, then on agent
    failure raises Unavailable(case_id) and moves the case to analysis_partial without
    recomputing them; a retry with a working script succeeds to analysed, keeping the same
    finding ids.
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

    make_rate_table(db_session, scheme="PRIVATE", entries=[{"code": "PROC1", "amount_paise": 100_000}])
    policy = make_policy(db_session, scheme="PRIVATE")
    case = svc_case(db_session, policy, [line("Consultation", 150_000, code="PROC1")])

    failing = FakeProvider()
    failing.time_out()
    failing.time_out()
    with pytest.raises(services.Unavailable) as exc:
        services.analyse(db_session, case.id, "uploader-1", provider=failing)
    assert exc.value.case_id == case.id
    assert exc.value.error_code == AI_UNAVAILABLE
    db_session.refresh(case)
    assert case.status == "analysis_partial"

    findings_before = current_findings(db_session, case.id)
    assert len(findings_before) == 1  # rules findings committed on the first (failed) run

    ok = FakeProvider()
    queue_steps(ok, recall_step(), submit_step([f.id for f in findings_before]))
    result = services.analyse(db_session, case.id, "uploader-1", provider=ok)
    assert result.status == "analysed"
    assert [f.id for f in current_findings(db_session, case.id)] == [f.id for f in findings_before]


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


def test_llm_context_part_is_untagged_but_guarded():
    """call_llm accepts an optional untagged context part (a ReAct transcript or a tool
    result that isn't bill/policy text); it is still covered by the outbound PHI guard.
    (AI-01, SEC-03, SEC-04)"""
    fake = FakeProvider()
    fake.queue('{"summary": "ok"}')
    call_llm(
        system="Narrate findings.",
        user_parts={},
        identity=None,
        schema_model=_Out,
        provider=fake,
        context="previous tool result: rate schedule was 1000 paise",
    )
    user = fake.calls[0]["user"]
    assert "previous tool result" in user
    assert "<bill_data>" not in user

    identity = CaseIdentity(case_id=1, patient_name="Ram Mehta")
    fake2 = FakeProvider()
    fake2.queue('{"summary": "would have succeeded"}')
    with pytest.raises(LLMError) as exc:
        call_llm(
            system="Narrate findings.",
            user_parts={},
            identity=identity,
            schema_model=_Out,
            provider=fake2,
            context=f"Patient {identity.patient_name}",
        )
    assert exc.value.error_code == PHI_GUARD_BLOCKED
    assert fake2.calls == []


def _agent_case(db_session) -> tuple:
    """One case with a single sure rate_above_schedule finding, for the agent tests below."""
    make_rate_table(db_session, scheme="PRIVATE", entries=[{"code": "PROC1", "amount_paise": 100_000}])
    policy = make_policy(db_session, scheme="PRIVATE")
    case = make_case(db_session, policy, [line("Consultation", rate_paise=150_000, code="PROC1")])
    findings = run_all_rules(db_session, case.id)
    db_session.commit()
    return case, findings


def _recall_step() -> dict:
    return {"thought": "recall first", "tool": TOOL_RECALL, "input": {}}


def test_ai04_confidence_set_only_by_code(db_session):
    """Confidence labels are set only by code, never by the agent/LLM. A submit that tries
    to smuggle a confidence value is rejected, and every finding's confidence after a run
    still matches what rules.py computed. (AI-04)"""
    case, findings = _agent_case(db_session)
    before = {f.id: f.confidence for f in findings}
    finding_id = next(iter(before))

    bad_submit = {
        "thought": "t",
        "tool": TOOL_SUBMIT,
        "input": {"findings": [{"finding_id": finding_id, "explanation": "x", "confidence": "sure"}]},
    }
    fake = FakeProvider()
    queue_steps(fake, _recall_step(), *([bad_submit] * (MAX_STEPS - 1)))

    with pytest.raises(AgentError) as exc:
        run_agent(db_session, case.id, provider=fake)
    assert exc.value.error_code == "max_steps"

    db_session.rollback()
    after = {f.id: f.confidence for f in db_session.query(Finding).filter(Finding.id.in_(list(before))).all()}
    assert after == before


def test_ai05_llm_never_writes_amount(db_session):
    """The LLM never writes, computes or invents an amount_paise. A submit carrying an
    amount, or referencing an unknown finding_id (i.e. inventing a new finding), is
    rejected, and every finding's amount after a run is unchanged. (AI-05, FR-27)"""
    case, findings = _agent_case(db_session)
    before = {f.id: f.amount_paise for f in findings}
    finding_id = next(iter(before))

    amount_submit = {
        "thought": "t",
        "tool": TOOL_SUBMIT,
        "input": {"findings": [{"finding_id": finding_id, "explanation": "x", "amount_paise": 1}]},
    }
    unknown_submit = {
        "thought": "t",
        "tool": TOOL_SUBMIT,
        "input": {"findings": [{"finding_id": 999_999, "explanation": "x"}]},
    }
    steps = [_recall_step(), amount_submit, unknown_submit, amount_submit, unknown_submit]
    steps += [amount_submit] * (MAX_STEPS - len(steps))
    fake = FakeProvider()
    queue_steps(fake, *steps)

    with pytest.raises(AgentError) as exc:
        run_agent(db_session, case.id, provider=fake)
    assert exc.value.error_code == "max_steps"

    db_session.rollback()
    after = {f.id: f.amount_paise for f in db_session.query(Finding).filter(Finding.id.in_(list(before))).all()}
    assert after == before


def test_ai06_agent_failure_response_shape(db_session, api):
    """Agent failure returns 503 with exactly {detail, case_id}, no bill text in detail;
    the case sits in analysis_partial holding the already-committed rules findings; a
    retry with a working script succeeds to analysed; and analysing again is refused
    (409). (AI-06)"""
    make_rate_table(db_session, scheme="PRIVATE", entries=[{"code": "PROC1", "amount_paise": 100_000}])
    policy = make_policy(db_session, scheme="PRIVATE")

    bill = {
        "header": {
            "scheme": "PRIVATE", "admission_date": "2026-06-01", "discharge_date": "2026-06-03",
            "bill_total_paise": 150_000, "package_code": None,
        },
        "lines": [
            {
                "line_no": 1, "description": "Consultation", "code": "PROC1", "quantity": 1,
                "rate_paise": 150_000, "amount_paise": 150_000, "service_date": "2026-06-01",
                "section": None,
            },
        ],
    }
    uploader = actor_headers(api, db_session, "uploader-1", role="uploader")
    r = api.post("/cases", headers=uploader, json={"policy_id": policy.id, "bill": bill})
    assert r.status_code == 201
    case_id = r.json()["id"]

    failing = FakeProvider()
    failing.time_out()
    failing.time_out()
    api.app.state.provider = failing
    r = api.post(f"/cases/{case_id}/analyse", headers=uploader)
    assert r.status_code == 503
    body = r.json()
    assert set(body) == {"detail", "case_id"}
    assert body["case_id"] == case_id
    assert "consultation" not in body["detail"].lower()

    r = api.get(f"/cases/{case_id}", headers=api_headers())
    assert r.json()["case"]["status"] == "analysis_partial"
    findings = r.json()["findings"]
    assert len(findings) == 1  # rules findings kept, committed before the agent step

    fake = FakeProvider()
    queue_steps(fake, recall_step(), submit_step([f["id"] for f in findings]))
    api.app.state.provider = fake
    r = api.post(f"/cases/{case_id}/analyse", headers=uploader)
    assert r.status_code == 200
    assert r.json()["case"]["status"] == "analysed"

    r = api.post(f"/cases/{case_id}/analyse", headers=uploader)
    assert r.status_code == 409
