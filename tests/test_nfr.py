"""Non-functional requirement tests (SPEC §11, §13)."""
from datetime import date, timezone

from app.db import utc_now
from app.models import Case, Policy


def test_nfr03_datetimes_are_utc(db_session):
    """db.utc_now() and every stored datetime are UTC and tz-aware. (NFR-03)"""
    now = utc_now()
    assert now.tzinfo == timezone.utc

    policy = Policy(
        scheme="PRIVATE",
        title="Test Policy",
        version="1",
        effective_from=date(2020, 1, 1),
        source_file="test_policy.md",
    )
    db_session.add(policy)
    db_session.flush()

    case = Case(
        patient_ref="PT-001",
        scheme="PRIVATE",
        policy_id=policy.id,
        admission_date=date(2026, 1, 1),
        discharge_date=date(2026, 1, 5),
        bill_total_paise=100000,
        uploaded_by="actor-1",
    )
    db_session.add(case)
    db_session.commit()
    case_id = case.id
    db_session.expunge(case)  # force a real reload, not the same in-memory object

    reloaded = db_session.get(Case, case_id)
    assert reloaded.created_at.tzinfo == timezone.utc
    assert abs((reloaded.created_at - now).total_seconds()) < 5
