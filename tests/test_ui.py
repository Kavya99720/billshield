"""SPEC §13: test_fr30_streamlit_pages_render (FR-30, FR-31, AI-06). Uses
streamlit.testing.v1.AppTest with httpx.Client.send monkeypatched to an in-memory
router — no network calls (NFR-02)."""
import json
from pathlib import Path

import httpx
import pytest
from streamlit.testing.v1 import AppTest

APP_PATH = Path(__file__).resolve().parent.parent / "ui" / "app.py"

CASE_ID = 1
POLICY = {
    "id": 1, "scheme": "PRIVATE", "title": "SYNTHETIC policy", "version": "v1",
    "effective_from": "2026-01-01", "effective_to": "2026-12-31", "source_file": "policy.md",
}
BILL_LINE = {
    "id": 10, "case_id": CASE_ID, "line_no": 1, "description": "Consultation", "code": "PROC1",
    "quantity": 1, "rate_paise": 150_000, "amount_paise": 150_000, "service_date": "2026-08-10",
    "category": "doctor_fee", "corrected": False, "corrected_at": None,
}
FINDING_SURE = {
    "id": 100, "case_id": CASE_ID, "analysis_run": 1, "bill_line_id": BILL_LINE["id"], "rate_entry_id": 5,
    "type": "rate_above_schedule", "confidence": "sure", "amount_paise": 250_000, "excluded_from_total": False,
    "citation_document": "PRIVATE rates", "citation_section": "PROC1", "citation_version": "v1",
    "citation_chunk": None, "explanation": "Billed above the scheduled rate.", "status": "proposed",
    "created_at": "2026-08-10T00:00:00Z", "updated_at": "2026-08-10T00:00:00Z",
}
FINDING_NEEDS_REVIEW = {
    **FINDING_SURE, "id": 101, "type": "possible_non_payable", "confidence": "needs_review",
    "amount_paise": 20_000, "citation_chunk": "Not payable: cosmetic items.", "status": "proposed",
}
FINDING_SUSPICIOUS = {
    **FINDING_SURE, "id": 102, "type": "suspicious_instruction_in_document", "confidence": "needs_review",
    "amount_paise": None, "excluded_from_total": True, "explanation": "Injection phrase detected.",
    "status": "proposed",
}
TOTALS = {
    "headline_paise": 250_000, "possibly_also_paise": 20_000, "proportionate_deduction_paise": 0,
    "itemisation_paise": 0, "not_checked_paise": 0, "not_checked_count": 0,
}
CASE = {
    "id": CASE_ID, "patient_ref": "SYN-00000001", "scheme": "PRIVATE", "policy_id": 1,
    "package_code": None, "admission_date": "2026-08-10", "discharge_date": "2026-08-13",
    "bill_total_paise": 150_000, "analysis_run": 1, "status": "analysed", "uploaded_by": "uploader-1",
    "created_at": "2026-08-10T00:00:00Z", "updated_at": "2026-08-10T00:00:00Z",
}
CASE_DETAIL = {
    "case": CASE, "bill_lines": [BILL_LINE],
    "findings": [FINDING_SURE, FINDING_NEEDS_REVIEW, FINDING_SUSPICIOUS],
    "totals": TOTALS, "gate_reasons": [],
}


def _json_response(request: httpx.Request, status_code: int, body: object) -> httpx.Response:
    return httpx.Response(status_code, request=request, content=json.dumps(body).encode())


def _router(request: httpx.Request) -> httpx.Response:
    method, path = request.method, request.url.path
    if method == "GET" and path == "/policies":
        return _json_response(request, 200, [POLICY])
    if method == "GET" and path == f"/cases/{CASE_ID}":
        return _json_response(request, 200, CASE_DETAIL)
    if method == "GET" and path == "/review-queue":
        return _json_response(request, 200, [CASE])
    if method == "POST" and path == f"/findings/{FINDING_SURE['id']}/review":
        return _json_response(
            request, 403,
            {"detail": "actor uploader-1 uploaded this case and cannot review its findings"},
        )
    if method == "POST" and path.endswith("/review"):
        return _json_response(
            request, 200,
            {"finding": {**FINDING_NEEDS_REVIEW, "status": "approved"}, "review": {
                "id": 1, "finding_id": FINDING_NEEDS_REVIEW["id"], "reviewer_id": "reviewer-1",
                "action": "approve", "reason": None, "edited_explanation": None,
                "created_at": "2026-08-10T00:00:00Z",
            }},
        )
    if method == "POST" and path == f"/cases/{CASE_ID}/analyse":
        return _json_response(request, 200, CASE_DETAIL)
    if method == "POST" and path == f"/cases/{CASE_ID}/letter":
        return _json_response(
            request, 201,
            {"id": 1, "case_id": CASE_ID, "finding_ids": [FINDING_SURE["id"]], "content": "Dear Hospital,...",
             "status": "draft", "generated_at": "2026-08-10T00:00:00Z"},
        )
    if method == "GET" and path == f"/cases/{CASE_ID}/letter":
        return _json_response(
            request, 200,
            {"id": 1, "case_id": CASE_ID, "finding_ids": [FINDING_SURE["id"]], "content": "Dear Hospital,...",
             "status": "draft", "generated_at": "2026-08-10T00:00:00Z"},
        )
    raise AssertionError(f"unexpected request: {method} {path}")


@pytest.fixture()
def app(monkeypatch):
    monkeypatch.setenv("BILLSHIELD_API_KEY", "test-key")
    monkeypatch.setenv("API_BASE", "http://testserver")

    def fake_send(self, request, **kwargs):
        return _router(request)

    monkeypatch.setattr(httpx.Client, "send", fake_send)

    at = AppTest.from_file(str(APP_PATH), default_timeout=30)
    at.session_state["actor"] = "reviewer-1"
    at.session_state["case_id"] = CASE_ID
    at.session_state["known_case_ids"] = [CASE_ID]
    return at


def test_fr30_streamlit_pages_render(app):
    """All FR-30 tabs render with no exception, offline, with the API mocked (NFR-02):
    the summary card shows the FR-31 headline and "possibly also" totals, and a 403
    (four-eyes) renders as a friendly message rather than a traceback."""
    at = app.run()
    assert not at.exception

    labels = [tab.label for tab in at.tabs]
    assert labels == ["Upload", "Findings", "Review", "Letter", "Review queue"]

    markdown_text = "\n".join(m.value for m in at.markdown)
    assert "You may be overcharged Rs 2,500.00" in markdown_text
    assert "Possibly also Rs 200.00 — needs review" in markdown_text

    approve_button = next(b for b in at.button if b.key == f"approve_{FINDING_SURE['id']}")
    approve_button.click().run()
    assert not at.exception
    error_text = "\n".join(e.value for e in at.error)
    assert "Four-eyes" in error_text
