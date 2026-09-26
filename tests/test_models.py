"""Schema-level tests for app/models.py: money, category, uniqueness and FK enforcement.

These are unit tests for the SPEC §5 schema, not the reserved §13 integration tests
(test_fr27_..., test_fr16_..., test_fr04_...), which land in tests/test_functional.py
once app/rules.py and app/services.py exist and can build a real analysis pipeline.

Setup rows are committed (not just flushed) so that a later db_session.rollback(),
used to recover from an expected IntegrityError, undoes only the failed insert and
leaves the already-committed fixtures in place.
"""
from datetime import date

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.models import BillLine, Case, Finding, Policy, Review


def _make_policy(session) -> Policy:
    policy = Policy(
        scheme="PRIVATE",
        title="Test Policy",
        version="1",
        effective_from=date(2020, 1, 1),
        source_file="test_policy.md",
    )
    session.add(policy)
    session.commit()
    return policy


def _make_case(session) -> Case:
    policy = _make_policy(session)
    case = Case(
        patient_ref="PT-001",
        scheme="PRIVATE",
        policy_id=policy.id,
        admission_date=date(2026, 1, 1),
        discharge_date=date(2026, 1, 5),
        bill_total_paise=100000,
        uploaded_by="actor-1",
    )
    session.add(case)
    session.commit()
    return case


def _make_bill_line(session, case: Case, **overrides) -> BillLine:
    defaults = dict(
        case_id=case.id,
        line_no=1,
        description="Room rent",
        quantity=1,
        rate_paise=100000,
        amount_paise=100000,
        service_date=date(2026, 1, 1),
    )
    defaults.update(overrides)
    line = BillLine(**defaults)
    session.add(line)
    session.commit()
    return line


def _make_finding(case: Case, line: BillLine, analysis_run: int) -> Finding:
    return Finding(
        case_id=case.id,
        analysis_run=analysis_run,
        bill_line_id=line.id,
        type="not_checked",
        confidence="needs_review",
        amount_paise=line.amount_paise,
        citation_document="doc",
        citation_section="sec",
        citation_version="v1",
    )


def test_negative_amount_paise_rejected(db_session):
    case = _make_case(db_session)
    with pytest.raises(IntegrityError):
        _make_bill_line(db_session, case, amount_paise=-100)


def test_float_amount_paise_rejected(db_session):
    case = _make_case(db_session)
    with pytest.raises(IntegrityError):
        db_session.execute(
            text(
                "INSERT INTO bill_lines "
                "(case_id, line_no, description, quantity, rate_paise, amount_paise, "
                "service_date, corrected) "
                "VALUES (:case_id, 1, 'x', 1, 100, 100.5, '2026-01-01', 0)"
            ),
            {"case_id": case.id},
        )
        db_session.commit()


def test_invalid_category_rejected(db_session):
    case = _make_case(db_session)
    with pytest.raises(IntegrityError):
        _make_bill_line(db_session, case, line_no=1, category="surgery")
    db_session.rollback()

    line = _make_bill_line(db_session, case, line_no=2, category=None)
    assert line.category is None


def test_finding_requires_bill_line_or_rate_entry(db_session):
    """Schema-level half of FR-27; the full pipeline test keeps the reserved name
    test_fr27_every_finding_has_citation_and_traceable_amount in test_functional.py."""
    case = _make_case(db_session)
    with pytest.raises(IntegrityError):
        db_session.add(
            Finding(
                case_id=case.id,
                analysis_run=case.analysis_run,
                bill_line_id=None,
                rate_entry_id=None,
                type="not_checked",
                confidence="needs_review",
                amount_paise=None,
                citation_document="doc",
                citation_section="sec",
                citation_version="v1",
            )
        )
        db_session.commit()


def test_finding_unique_case_run_bill_line_type(db_session):
    case = _make_case(db_session)
    line = _make_bill_line(db_session, case)

    db_session.add(_make_finding(case, line, analysis_run=1))
    db_session.commit()

    with pytest.raises(IntegrityError):
        db_session.add(_make_finding(case, line, analysis_run=1))
        db_session.commit()
    db_session.rollback()

    # a new analysis_run (FR-04 line correction) is a different key, so it succeeds
    db_session.add(_make_finding(case, line, analysis_run=2))
    db_session.commit()


def test_foreign_keys_enforced(db_session):
    with pytest.raises(IntegrityError):
        db_session.add(
            BillLine(
                case_id=999999,
                line_no=1,
                description="x",
                quantity=1,
                rate_paise=100,
                amount_paise=100,
                service_date=date(2026, 1, 1),
            )
        )
        db_session.commit()


def test_review_reject_requires_reason(db_session):
    case = _make_case(db_session)
    line = _make_bill_line(db_session, case)
    finding = _make_finding(case, line, analysis_run=case.analysis_run)
    db_session.add(finding)
    db_session.commit()

    with pytest.raises(IntegrityError):
        db_session.add(
            Review(finding_id=finding.id, reviewer_id="r1", action="reject", reason=None)
        )
        db_session.commit()
    db_session.rollback()

    db_session.add(
        Review(
            finding_id=finding.id,
            reviewer_id="r1",
            action="reject",
            reason="Legitimate re-administration",
        )
    )
    db_session.commit()

    db_session.add(Review(finding_id=finding.id, reviewer_id="r1", action="approve", reason=None))
    db_session.commit()
