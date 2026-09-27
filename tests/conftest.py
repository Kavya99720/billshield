"""Shared pytest fixtures: a real, temp-file SQLite database per test. (NFR-02)"""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.db import init_db, make_engine

API_KEY = "test-key"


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
    test/call to script the /analyse endpoint's FakeProvider."""
    import app.llm as llm_module
    from app.main import create_app

    monkeypatch.setenv("BILLSHIELD_API_KEY", API_KEY)
    monkeypatch.setattr(llm_module, "RETRY_BACKOFF_SECONDS", 0)

    app = create_app(engine=db_engine)
    with TestClient(app) as client:
        yield client


def api_headers(actor: str | None = None, key: str = API_KEY) -> dict:
    headers = {"X-API-Key": key}
    if actor:
        headers["X-Actor-Id"] = actor
    return headers
