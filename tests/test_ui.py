"""SPEC §13: test_fr30_streamlit_pages_render (FR-30, FR-31, AI-06). Uses
streamlit.testing.v1.AppTest with the UI's httpx calls routed into the real FastAPI app
via fastapi.testclient — a temp DB seeded through scripts.seed_samples.seed, with a
FakeProvider-style stand-in for the agent — so any future mismatch between ui/app.py and
app/schemas.py fails this test. No network calls (NFR-02)."""
import json
from pathlib import Path

import httpx
import pytest
from sqlalchemy.orm import sessionmaker
from streamlit.testing.v1 import AppTest

from app import rules
from app.letters import format_rupees
from conftest import API_KEY, make_account
from scripts.seed_samples import seed

APP_PATH = Path(__file__).resolve().parent.parent / "ui" / "app.py"
SAMPLE_BILLS = Path(__file__).resolve().parent.parent / "samples" / "bills"


class _AutoSubmitProvider:
    """Recalls first (AI-11), then submits every finding of the case's current
    analysis_run with a fixed explanation — querying the real DB after rules.py has
    already run and committed, so this doesn't need to know finding ids in advance."""

    def __init__(self, engine, case_id: int) -> None:
        self._engine = engine
        self._case_id = case_id
        self._step = 0

    def complete(self, system: str, user: str, timeout_s: int) -> str:
        self._step += 1
        if self._step == 1:
            return json.dumps({"thought": "recall first", "tool": "recall_reviewer_feedback", "input": {}})
        session = sessionmaker(bind=self._engine)()
        try:
            finding_ids = [f.id for f in rules.current_findings(session, self._case_id)]
        finally:
            session.close()
        return json.dumps(
            {
                "thought": "done",
                "tool": "submit_findings",
                "input": {
                    "findings": [
                        {"finding_id": fid, "explanation": "Narrated for the review."} for fid in finding_ids
                    ]
                },
            }
        )


@pytest.fixture()
def ui_env(monkeypatch, db_engine, db_session, api):
    """Wires the Streamlit script's httpx.request calls to the real FastAPI app (via the
    `api` TestClient fixture, which already has the API key + fake-LLM backoff configured,
    NFR-02) and seeds the reference data it needs (rate tables, policies). Also seeds a
    "uploader-1" account with role reviewer — the same person both uploads a case and
    later tries to review it, so the four-eyes rule (§2) is the one that denies them,
    not the SEC-15 role check."""
    seed(db_session)
    monkeypatch.setenv("BILLSHIELD_API_KEY", API_KEY)
    _reviewer, password = make_account(db_session, "uploader-1", role="reviewer")

    def fake_request(method, url, *, json=None, headers=None, timeout=None, **kwargs):
        parsed = httpx.URL(url)
        path = parsed.path
        if parsed.query:
            path += "?" + parsed.query.decode()
        return api.request(method, path, json=json, headers=headers)

    monkeypatch.setattr(httpx, "request", fake_request)

    at = AppTest.from_file(str(APP_PATH), default_timeout=60)
    return at, api, db_engine, password


def test_fr30_streamlit_pages_render(ui_env):
    """All FR-30 tabs render with no exception, offline, against the real API (NFR-02):
    an upload-to-findings flow shows the FR-31 summary card matching rules.compute_totals,
    and a 403 (four-eyes) renders as a friendly message rather than a traceback."""
    at, api, db_engine, password = ui_env

    at.run()
    assert not at.exception
    assert at.tabs == []  # not signed in yet: only the login form (FR-32)

    # --- Sign in (FR-32) ---
    at.text_input(key="login_username").set_value("uploader-1")
    at.text_input(key="login_password").set_value(password)
    at.button(key="login_btn").click().run()
    assert not at.exception
    labels = [tab.label for tab in at.tabs]
    assert labels == ["Upload", "Findings", "Review", "Letter", "Review queue"]

    # --- Upload: a real demo bill through the mocked-to-real-API UI (FR-01, FR-02) ---
    bill_bytes = (SAMPLE_BILLS / "demo_private_bill.json").read_bytes()
    at.file_uploader(key="upload_file").set_value(("demo_private_bill.json", bill_bytes, "application/json"))
    at.run()
    assert not at.exception
    at.button(key="upload_btn").click().run()
    assert not at.exception

    case_id = at.session_state["case_id"]
    assert isinstance(case_id, int)
    success_text = "\n".join(s.value for s in at.success)
    assert f"Case {case_id} created" in success_text
    assert "status: extracted" in success_text  # demo bill's lines sum to its bill_total_paise

    # --- Findings: analyse, with a real agent run driven by a scripted provider ---
    api.app.state.provider = _AutoSubmitProvider(db_engine, case_id)
    at.button(key="analyse_btn").click().run()
    assert not at.exception

    expected = rules.compute_totals(sessionmaker(bind=db_engine)(), case_id)
    markdown_text = "\n".join(m.value for m in at.markdown)
    assert f"You may be overcharged {format_rupees(expected.headline_paise)}" in markdown_text
    assert f"Possibly also {format_rupees(expected.possibly_also_paise)} — needs review" in markdown_text

    # --- Review: the four-eyes rule (uploader-1 uploaded this case) renders as a
    # friendly message, not a traceback (§2, FR-17) ---
    approve_buttons = [b for b in at.button if b.key and b.key.startswith("approve_")]
    assert approve_buttons, "expected at least one proposed finding to review"
    approve_buttons[0].click().run()
    assert not at.exception
    error_text = "\n".join(e.value for e in at.error)
    assert "Four-eyes" in error_text
