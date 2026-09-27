"""FastAPI app factory, router mount, /health. (FR-21)

Layering (NFR-07): imports app.routes and app.db only.
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncIterator, Optional

from fastapi import FastAPI
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from app.db import engine as default_engine
from app.db import init_db
from app.routes import install_error_handlers, router


def create_app(engine: Optional[Engine] = None, provider: Optional[object] = None) -> FastAPI:
    """Build the app. `engine` defaults to app.db's module-level engine (billshield.db);
    tests pass their own temp-file engine. `provider` defaults to None, meaning app.llm's
    real Claude CLI provider; tests pass a FakeProvider (NFR-02)."""
    bound_engine = engine or default_engine

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        init_db(bound_engine)
        yield

    app = FastAPI(title="BillShield", lifespan=lifespan)
    app.state.session_factory = sessionmaker(bind=bound_engine, autoflush=False)
    app.state.provider = provider

    app.include_router(router)
    install_error_handlers(app)

    @app.get("/health", tags=["health"])
    def health() -> dict:
        """No auth required (FR-21)."""
        return {"status": "ok"}

    return app


app = create_app()
