"""SYNTHETIC test data builders for functional, rules and security tests. No real patient data."""
import json
from datetime import date, timedelta
from typing import Optional

from app import rules, services
from app.extract import BillHeader, ExtractedBill, ExtractedLine, IdentityFields
from app.llm import FakeProvider
from app.models import (
    AgentMemory,
    BillLine,
    Case,
    Finding,
    Policy,
    PolicyChunk,
    PolicyLimits,
    RateEntry,
    RateTable,
    Review,
)
from app.rag import chunk_policy

ADMISSION = date(2026, 6, 1)
DAY2 = ADMISSION + timedelta(days=1)


def make_rate_table(session, scheme: str = "PRIVATE", entries=(), version: str = "2026.1") -> RateTable:
    """entries: dicts with code, amount_paise and optional inclusions (list of patterns)."""
    table = RateTable(
        scheme=scheme,
        name=f"SYNTHETIC {scheme} rates",
        version=version,
        effective_from=date(2026, 1, 1),
        effective_to=date(2026, 12, 31),
        source_file=f"synthetic_{scheme.lower()}.csv",
    )
    session.add(table)
    session.flush()
    for e in entries:
        inclusions = e.get("inclusions")
        session.add(
            RateEntry(
                rate_table_id=table.id,
                code=e["code"],
                name=e.get("name", e["code"]),
                amount_paise=e["amount_paise"],
                inclusions=json.dumps(inclusions) if inclusions else None,
                effective_from=table.effective_from,
                effective_to=table.effective_to,
            )
        )
    session.commit()
    return table


def entry(table: RateTable, code: str) -> RateEntry:
    return next(e for e in table.rate_entries if e.code == code)


def make_policy(
    session,
    text: str = "",
    scheme: str = "PRIVATE",
    title: str = "SYNTHETIC policy",
    limits: Optional[dict] = None,
) -> Policy:
    """limits: PolicyLimits fields; exactly one cap form must be given."""
    policy = Policy(
        scheme=scheme,
        title=title,
        version="v1",
        effective_from=date(2026, 1, 1),
        effective_to=date(2026, 12, 31),
        source_file=f"{title}.md",
    )
    session.add(policy)
    session.flush()
    for section, index, chunk_text in chunk_policy(text):
        session.add(
            PolicyChunk(policy_id=policy.id, section=section, chunk_index=index, text=chunk_text)
        )
    if limits is not None:
        fields = {"sum_insured_paise": 50_000_000, "copay_percent": 0, **limits}
        session.add(PolicyLimits(policy_id=policy.id, **fields))
    session.commit()
    return policy


def line(
    description: str,
    rate_paise: int,
    quantity: int = 1,
    code: Optional[str] = None,
    category: Optional[str] = None,
    service_date: date = ADMISSION,
    amount_paise: Optional[int] = None,
) -> dict:
    return dict(
        description=description,
        rate_paise=rate_paise,
        quantity=quantity,
        code=code,
        category=category,
        service_date=service_date,
        amount_paise=rate_paise * quantity if amount_paise is None else amount_paise,
    )


def make_case(
    session,
    policy: Policy,
    lines: list[dict],
    package_code: Optional[str] = None,
    bill_total_paise: Optional[int] = None,
) -> Case:
    """Bill total defaults to the sum of line amounts, so the extraction gate passes."""
    total = sum(l["amount_paise"] for l in lines) if bill_total_paise is None else bill_total_paise
    case = Case(
        patient_ref="SYN-0001",
        scheme=policy.scheme,
        policy_id=policy.id,
        package_code=package_code,
        admission_date=ADMISSION,
        discharge_date=ADMISSION + timedelta(days=4),
        bill_total_paise=total,
        uploaded_by="uploader-1",
    )
    session.add(case)
    session.flush()
    for no, fields in enumerate(lines, start=1):
        session.add(BillLine(case_id=case.id, line_no=no, **fields))
    session.commit()
    return case


def svc_case(
    session,
    policy: Policy,
    lines: list[dict],
    package_code: Optional[str] = None,
    bill_total_paise: Optional[int] = None,
    identity: Optional[dict] = None,
    uploaded_by: str = "uploader-1",
) -> Case:
    """Build a case through services.create_case (not a raw insert), so its bill lines,
    identity and initial audit/gate transition all go through the real write path. Bill
    total defaults to the sum of line amounts so the extraction gate passes. `identity`
    is an optional dict of IdentityFields kwargs (patient_name, uhid, phone, aadhaar,
    address, date_of_birth). (FR-01)"""
    total = sum(l["amount_paise"] for l in lines) if bill_total_paise is None else bill_total_paise
    header = BillHeader(
        scheme=policy.scheme,
        admission_date=ADMISSION,
        discharge_date=ADMISSION + timedelta(days=4),
        bill_total_paise=total,
        package_code=package_code,
    )
    extracted_lines = [
        ExtractedLine(
            line_no=no,
            description=fields["description"],
            code=fields.get("code"),
            quantity=fields["quantity"],
            rate_paise=fields["rate_paise"],
            amount_paise=fields["amount_paise"],
            service_date=fields["service_date"],
            category=fields.get("category"),
        )
        for no, fields in enumerate(lines, start=1)
    ]
    bill = ExtractedBill(
        header=header,
        lines=extracted_lines,
        identity=IdentityFields(**(identity or {})),
        method="json",
    )
    return services.create_case(session, bill, policy.id, uploaded_by)


def of_type(findings, type_: str) -> list:
    return [f for f in findings if f.type == type_]


def line_id(case: Case, line_no: int) -> int:
    return next(l.id for l in case.bill_lines if l.line_no == line_no)


def queue_steps(fake, *steps: dict) -> None:
    """Queue a sequence of scripted ReAct turns ({thought, tool, input}) on a FakeProvider."""
    for step in steps:
        fake.queue(json.dumps(step))


def recall_step() -> dict:
    return {"thought": "recall first", "tool": "recall_reviewer_feedback", "input": {}}


def submit_step(finding_ids: list[int], explanation: str = "Narrated.") -> dict:
    return {
        "thought": "done",
        "tool": "submit_findings",
        "input": {"findings": [{"finding_id": fid, "explanation": explanation} for fid in finding_ids]},
    }


def analyse_success(db, case: Case, actor_id: str = "uploader-1", explanation: str = "Narrated.") -> Case:
    """Drive services.analyse to a successful `analysed` state offline, without needing to
    know finding ids in advance: force analysis_partial first (which still computes and
    commits the rules findings), then retry with a script built from the now-known ids.
    (AI-02, AI-06)"""
    import app.llm as llm_module

    original_backoff = llm_module.RETRY_BACKOFF_SECONDS
    llm_module.RETRY_BACKOFF_SECONDS = 0
    try:
        forced_fail = FakeProvider()
        forced_fail.time_out()
        forced_fail.time_out()
        try:
            services.analyse(db, case.id, actor_id, provider=forced_fail)
        except services.Unavailable:
            pass
        finding_ids = [f.id for f in rules.current_findings(db, case.id)]
        ok = FakeProvider()
        queue_steps(ok, recall_step(), submit_step(finding_ids, explanation))
        return services.analyse(db, case.id, actor_id, provider=ok)
    finally:
        llm_module.RETRY_BACKOFF_SECONDS = original_backoff


def make_memory(session, case: Case, finding_type: str, reason: str, scheme: Optional[str] = None) -> AgentMemory:
    """A synthetic rejection lesson: Finding -> Review -> AgentMemory, seeded directly (FR-18).

    The seed finding is placed on a negative, decrementing analysis_run so it never
    collides with the case's real (positive) current-run findings under the
    (case_id, analysis_run, bill_line_id, type) unique constraint.
    """
    line = case.bill_lines[0]
    seed_run = -(session.query(AgentMemory).count() + 1)
    finding = Finding(
        case_id=case.id,
        analysis_run=seed_run,
        bill_line_id=line.id,
        type=finding_type,
        confidence="needs_review",
        amount_paise=line.amount_paise,
        citation_document="BillShield rules",
        citation_section="FR-18",
        citation_version="2026-09-26",
        status="rejected",
    )
    session.add(finding)
    session.flush()
    review = Review(finding_id=finding.id, reviewer_id="reviewer-1", action="reject", reason=reason)
    session.add(review)
    session.flush()
    memory = AgentMemory(
        scope=f"{finding_type}:{scheme or case.scheme}",
        finding_type=finding_type,
        reason=reason,
        source_review_id=review.id,
    )
    session.add(memory)
    session.commit()
    return memory
