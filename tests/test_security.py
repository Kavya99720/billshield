"""Security tests (SPEC §10). Synthetic values only (POLICY §1)."""
from datetime import date

from app.masking import dates_to_day_offsets, load_identity, mask_text, scan
from app.models import CaseIdentity


def _identity(**overrides) -> CaseIdentity:
    defaults = dict(
        case_id=1,
        patient_name="Ram Mehta",
        uhid="MH0123456789",
        phone="9876543210",
        aadhaar="123456789012",
        address="12 MG Road, Pune",
        date_of_birth=date(1990, 3, 15),
    )
    defaults.update(overrides)
    return CaseIdentity(**defaults)


def test_sec02_two_pass_masking():
    """Two-pass PHI masking covers name parts, Aadhaar/phone/email formats,
    leaves doctor names untouched, is word-bounded, is idempotent, and scan()
    reflects exactly what mask_text() would still change. (SEC-02)"""
    identity = _identity()

    # name parts: full name and each part, wherever they appear alone
    text = "Patient Ram Mehta was seen. Ram was stable. Mehta's vitals normal."
    masked = mask_text(text, identity)
    assert "Ram" not in masked and "Mehta" not in masked
    assert masked.count(TOKEN_PATIENT := "[PATIENT]") >= 3

    # word boundaries: a name part must never match inside a larger word
    boundary_text = "The program was reviewed by Dr. Pramod Rao."
    boundary_masked = mask_text(boundary_text, identity)
    assert "program" in boundary_masked
    assert "Pramod" in boundary_masked
    assert TOKEN_PATIENT not in boundary_masked

    # Aadhaar in three spacings
    for aadhaar_text in ("1234 5678 9012", "1234-5678-9012", "123456789012"):
        assert mask_text(aadhaar_text, None) == "[AADHAAR]"

    # phone: pass 2 generic forms (no known identity)
    for phone_text in ("9876543210", "+91 9876543210", "09876543210"):
        assert mask_text(phone_text, None) == "[PHONE]"

    # phone: pass 1 "any spacing" for a known identity value
    for phone_text in ("98765 43210", "9876-543210"):
        assert mask_text(phone_text, identity) == "[PHONE]"

    # email
    assert mask_text("Contact: patient.test@example.com", None) == "Contact: [EMAIL]"

    # doctor name untouched (never in case_identity)
    doctor_text = "Dr. Suresh Iyer performed the procedure."
    assert mask_text(doctor_text, identity) == doctor_text

    # idempotence: masking twice equals masking once
    once = mask_text(text, identity)
    twice = mask_text(once, identity)
    assert once == twice

    # scan(): finds leftovers on raw text, [] once masked
    assert scan(text, identity) != []
    assert scan(mask_text(text, identity), identity) == []


def test_dates_to_day_offsets():
    """Exact dates become day offsets relative to admission_date. (SEC-02)"""
    admission = date(2026, 1, 1)
    dates = [date(2026, 1, 1), date(2026, 1, 2), date(2026, 1, 5)]
    assert dates_to_day_offsets(dates, admission) == ["day 1", "day 2", "day 5"]


def test_load_identity_reads_case_identity(db_session):
    """load_identity is the read path for case_identity; returns None when absent."""
    from app.models import Case, Policy

    policy = Policy(
        scheme="PRIVATE",
        title="Test Policy",
        version="1",
        effective_from=date(2020, 1, 1),
        source_file="test_policy.md",
    )
    db_session.add(policy)
    db_session.commit()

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

    db_session.add(CaseIdentity(case_id=case.id, patient_name="Ram Mehta"))
    db_session.commit()

    identity = load_identity(db_session, case.id)
    assert identity is not None
    assert identity.patient_name == "Ram Mehta"

    assert load_identity(db_session, 999999) is None
