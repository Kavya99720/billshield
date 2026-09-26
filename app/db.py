"""Database engine, session and UTC clock. (NFR-03)"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Iterator, Optional

from dotenv import load_dotenv
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.types import DateTime, TypeDecorator

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///billshield.db")


def utc_now() -> datetime:
    """Current time as a tz-aware UTC datetime. (NFR-03)"""
    return datetime.now(timezone.utc)


class UTCDateTime(TypeDecorator):
    """SQLite has no timezone-aware storage, so a plain DateTime round-trips naive.
    Stores UTC-normalized naive values and always returns tz-aware UTC on read (NFR-03)."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: Optional[datetime], dialect) -> Optional[datetime]:
        if value is None:
            return None
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).replace(tzinfo=None)

    def process_result_value(self, value: Optional[datetime], dialect) -> Optional[datetime]:
        if value is None:
            return None
        return value.replace(tzinfo=timezone.utc)


def make_engine(database_url: str) -> Engine:
    """Build an engine with SQLite foreign-key enforcement turned on for every connection."""
    is_sqlite = database_url.startswith("sqlite")
    connect_args = {"check_same_thread": False} if is_sqlite else {}
    engine = create_engine(database_url, connect_args=connect_args)

    if is_sqlite:
        @event.listens_for(engine, "connect")
        def _enable_foreign_keys(dbapi_connection, connection_record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    return engine


engine = make_engine(DATABASE_URL)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


class Base(DeclarativeBase):
    pass


def get_db() -> Iterator[Session]:
    """FastAPI-style session dependency."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db(engine_: Optional[Engine] = None) -> None:
    """Create every table in Base.metadata (SPEC §5). Used by tests and scripts, never by routes."""
    Base.metadata.create_all(bind=engine_ or engine)
