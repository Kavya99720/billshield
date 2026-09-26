"""Shared pytest fixtures: a real, temp-file SQLite database per test. (NFR-02)"""
import pytest
from sqlalchemy.orm import sessionmaker

from app.db import init_db, make_engine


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
