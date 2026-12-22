"""app/extract.py unit edge cases (FR-02). Fake LLM only, offline (NFR-02)."""
import json

import pytest

from app.extract import ExtractionError, extract_json, extract_text
from app.llm import FakeProvider, LLMError

VALID_JSON = {
    "header": {
        "scheme": "PRIVATE",
        "admission_date": "2026-06-01",
        "discharge_date": "2026-06-02",
        "bill_total_paise": 40_000,
        "package_code": None,
    },
    "lines": [
        {
            "line_no": 1,
            "description": "CBC",
            "code": None,
            "quantity": 1,
            "rate_paise": 40_000,
            "amount_paise": 40_000,
            "service_date": "2026-06-01",
            "section": "Investigations",
        }
    ],
}


def test_json_paise_field_must_be_int_not_float():
    """A float where paise is expected is rejected, never silently truncated. (FR-02, ADR 0001)"""
    data = json.loads(json.dumps(VALID_JSON))
    data["header"]["bill_total_paise"] = 40_000.5
    with pytest.raises(ExtractionError) as exc:
        extract_json(data)
    assert exc.value.error_code == "invalid_json_bill"


def test_fr02_malformed_pdf_is_invalid_input_not_a_crash(db_session):
    """Bytes that are not a readable PDF raise ExtractionError("invalid_pdf"), which the
    upload service maps to a 400, instead of leaking a parser exception (a 500). (FR-01, FR-02)"""
    import base64

    from app import services
    from app.extract import extract_pdf

    for junk in (b"this is not a pdf", b""):
        with pytest.raises(ExtractionError) as exc:
            extract_pdf(junk)
        assert exc.value.error_code == "invalid_pdf"

    with pytest.raises(services.BadRequest):
        services.upload_case(
            db_session, 1, "uploader-1", pdf_base64=base64.b64encode(b"this is not a pdf").decode()
        )


def test_llm_fallback_bad_amount_string_raises():
    """A fallback line whose amount doesn't convert to paise fails extraction, never a
    guessed number. (FR-02, AI-05)"""
    text = (
        "Scheme: PRIVATE\n"
        "Admission Date: 01/07/2026\n"
        "Discharge Date: 02/07/2026\n"
        "Grand Total: 100\n"
        "Assorted pharmacy items dispensed together during the stay, see invoice.\n"
    )
    fake = FakeProvider()
    fake.queue(
        json.dumps(
            {
                "lines": [
                    {
                        "line_no": "1",
                        "description": "Tab X",
                        "code": None,
                        "quantity": "1",
                        "rate": "10",
                        "amount": "not-a-number",
                        "service_day": "day 1",
                        "section": "Pharmacy",
                    }
                ]
            }
        )
    )
    with pytest.raises(ExtractionError) as exc:
        extract_text(text, provider=fake)
    assert exc.value.error_code == "fallback_invalid_line"


def test_llm_fallback_blocked_when_body_still_carries_phi():
    """The outbound guard blocks the fallback call if a PHI pattern survives in the body
    text, independent of identity. (SEC-03, FR-02)"""
    text = (
        "Scheme: PRIVATE\n"
        "Admission Date: 01/07/2026\n"
        "Discharge Date: 02/07/2026\n"
        "Grand Total: 100\n"
        "Line mentions aadhaar 123412341234 inadvertently, no table here.\n"
    )
    fake = FakeProvider()
    fake.queue('{"lines": []}')
    with pytest.raises(LLMError) as exc:
        extract_text(text, provider=fake)
    assert exc.value.error_code == "phi_guard_blocked"
    assert fake.calls == []
