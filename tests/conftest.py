"""Shared pytest fixtures: a real, temp-file SQLite database per test. (NFR-02)"""
import secrets

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app import accounts
from app.db import init_db, make_engine
from app.models import Reviewer

API_KEY = "test-key"
SESSION_SECRET = "test-session-secret-not-a-real-secret"


@pytest.fixture()
def db_engine(tmp_path):
    url = f"sqlite:///{tmp_path / 'test.db'}"
    engine = make_engine(url)
    init_db(engine)
    yield engine
    engine.dispose()


@pytest.fixture()
def db_session(db_engine):
    session_local = sessionmaker(bind=db_engine)
    session = session_local()
    yield session
    session.close()


@pytest.fixture()
def api(db_engine, monkeypatch):
    """A FastAPI TestClient wired to db_engine, API key set, LLM retry backoff disabled
    so timeouts are instant offline (NFR-02). `api.app.state.provider` can be set per
    test/call to script the /analyse endpoint's FakeProvider. Session secret is set and
    scrypt cost parameters are cheapened so login/session tests stay under NFR-04's 10s
    budget; production keeps the expensive defaults in app/accounts.py."""
    import app.llm as llm_module
    from app.main import create_app

    monkeypatch.setenv("BILLSHIELD_API_KEY", API_KEY)
    monkeypatch.setenv("SESSION_SECRET", SESSION_SECRET)
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "false")
    monkeypatch.setenv("SESSION_TTL_MINUTES", "480")
    monkeypatch.setenv("LOGIN_MAX_FAILURES", "5")
    monkeypatch.setenv("LOGIN_WINDOW_MINUTES", "15")
    monkeypatch.setattr(llm_module, "RETRY_BACKOFF_SECONDS", 0)
    monkeypatch.setattr(accounts, "SCRYPT_N", 2**10)
    monkeypatch.setattr(accounts, "SCRYPT_R", 4)
    monkeypatch.setattr(accounts, "SCRYPT_P", 1)

    app = create_app(engine=db_engine)
    with TestClient(app) as client:
        yield client


def api_headers(actor: str | None = None, key: str = API_KEY) -> dict:
    """For the /admin/* API-key + X-Actor-Id path only (SEC-21) — every other write
    goes through the login() helper below."""
    headers = {"X-API-Key": key}
    if actor:
        headers["X-Actor-Id"] = actor
    return headers


def make_account(db_session, username: str, role: str = "reviewer", *, active: bool = True) -> tuple[Reviewer, str]:
    """Creates a reviewer/uploader with a random per-call password (never a literal in
    the repo) and returns (reviewer, password)."""
    password = secrets.token_urlsafe(16)
    reviewer = accounts.upsert_reviewer(
        db_session, username, f"Synthetic {username}", password, role, actor_id="test-setup", active=active,
    )
    db_session.commit()
    return reviewer, password


def login(api, username: str, password: str) -> dict:
    """Logs in via POST /auth/login and returns headers (Cookie + X-CSRF-Token) ready
    to attach to a session-authenticated write. Raises AssertionError on a non-200."""
    r = api.post("/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    csrf = r.json()["csrf_token"]
    cookie = r.cookies.get(accounts.COOKIE_NAME)
    assert cookie, "login did not set the session cookie"
    return {"Cookie": f"{accounts.COOKIE_NAME}={cookie}", "X-CSRF-Token": csrf}


_COMMON_ACTORS = (
    ("uploader-1", "uploader"), ("uploader-2", "uploader"),
    ("reviewer-1", "reviewer"), ("reviewer-2", "reviewer"),
    ("admin-1", "admin"),
)


@pytest.fixture(autouse=True)
def _seed_common_actors(request, monkeypatch):
    """Auto-creates the synthetic actor usernames used as literal strings throughout the
    suite (uploader-1, reviewer-1, ...) as real `reviewers` rows, so
    services.review_finding's "uploader must be a known reviewer" check (SEC-15) doesn't
    require every pre-existing test to build its own account. Only runs for tests that
    use the database; a no-DB unit test seeds nothing. Cheapens scrypt cost unconditionally
    here (not only inside the `api` fixture) so a db_session-only test isn't slowed down
    by 5 expensive-parameter hashes."""
    if "db_session" not in request.fixturenames and "api" not in request.fixturenames:
        return
    monkeypatch.setattr(accounts, "SCRYPT_N", 2**10)
    monkeypatch.setattr(accounts, "SCRYPT_R", 4)
    monkeypatch.setattr(accounts, "SCRYPT_P", 1)
    db = request.getfixturevalue("db_session") if "db_session" in request.fixturenames else request.getfixturevalue("api").app.state.session_factory()
    for username, role in _COMMON_ACTORS:
        accounts.upsert_reviewer(db, username, f"Synthetic {username}", secrets.token_urlsafe(16), role, actor_id="test-setup")
    db.commit()


def actor_headers(api, db_session, username: str, role: str = "reviewer") -> dict:
    """Creates/resets `username` as a reviewer account (role defaults to "reviewer") and
    logs in, returning session+CSRF headers. For tests exercising the now session-only
    write routes (POST /cases, line correction, /analyse, POST /letter,
    POST /findings/{id}/review) in place of the old api_headers(actor) (SEC-21)."""
    _, password = make_account(db_session, username, role=role)
    return login(api, username, password)
