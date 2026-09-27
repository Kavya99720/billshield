"""API-key check (admin-only) and the session/CSRF/four-eyes-role dependencies used by
every other route. (SEC-01, SEC-12-SEC-21)

Layering (NFR-07): imports app.accounts and stdlib/fastapi/sqlalchemy only; never
app.services, app.models, app.rules or app.llm. Type hints stay as strings
(`from __future__ import annotations`) so no model class needs importing here.
"""
from __future__ import annotations

import hmac
import os
from typing import Iterator

from fastapi import Depends, Header, HTTPException, Request
from sqlalchemy.orm import Session

from app import accounts

API_KEY_ENV_VAR = "BILLSHIELD_API_KEY"
API_KEY_HEADER = "X-API-Key"
ACTOR_HEADER = "X-Actor-Id"


def get_session(request: Request) -> Iterator[Session]:
    """A session bound to the app's configured engine (see app.main.create_app). Shared
    by every dependency below and by app.routes, so a single request uses one
    transaction throughout."""
    session = request.app.state.session_factory()
    try:
        yield session
    finally:
        session.close()


def _valid_api_key(request: Request) -> bool:
    configured = os.environ.get(API_KEY_ENV_VAR, "")
    provided = request.headers.get(API_KEY_HEADER)
    return bool(configured and provided and hmac.compare_digest(provided, configured))


def require_api_key(x_api_key: str | None = Header(default=None, alias=API_KEY_HEADER)) -> None:
    """/admin/* only (SEC-01, revised): every other write is session-only (SEC-21).
    Fails closed: an unset or empty configured key, or a missing/wrong header, is 401."""
    configured = os.environ.get(API_KEY_ENV_VAR, "")
    if not configured or not x_api_key or not hmac.compare_digest(x_api_key, configured):
        raise HTTPException(status_code=401, detail="invalid or missing API key")


def require_actor(x_actor_id: str | None = Header(default=None, alias=ACTOR_HEADER)) -> str:
    """/admin/* only. A missing or blank X-Actor-Id is 400 (SEC-01)."""
    if not x_actor_id or not x_actor_id.strip():
        raise HTTPException(status_code=400, detail="X-Actor-Id header is required")
    return x_actor_id


def _resolve(request: Request, db: Session) -> tuple:
    """Returns (reviewer, session_row, raw_token) or raises 401/503. (SEC-16)"""
    cookie_value = request.cookies.get(accounts.COOKIE_NAME)
    try:
        resolved = accounts.resolve_session(db, cookie_value)
    except accounts.SessionSecretUnset:
        raise HTTPException(status_code=503, detail="session_secret_unset")
    if resolved is None:
        raise HTTPException(status_code=401, detail="invalid or missing session")
    return resolved


def _check_csrf(request: Request, raw_token: str) -> None:
    """SEC-17."""
    try:
        expected = accounts.csrf_token_for(raw_token)
    except accounts.SessionSecretUnset:
        raise HTTPException(status_code=503, detail="session_secret_unset")
    provided = request.headers.get("X-CSRF-Token", "")
    if not provided or not hmac.compare_digest(provided, expected):
        raise HTTPException(status_code=403, detail="missing or invalid CSRF token")


def require_reader(request: Request, db: Session = Depends(get_session)) -> None:
    """Every GET route: a valid session or the API key (SEC-01, revised)."""
    if _valid_api_key(request):
        return
    try:
        resolved = accounts.resolve_session(db, request.cookies.get(accounts.COOKIE_NAME))
    except accounts.SessionSecretUnset:
        raise HTTPException(status_code=503, detail="session_secret_unset")
    if resolved is None:
        raise HTTPException(status_code=401, detail="invalid or missing API key/session")


def require_writer(request: Request, db: Session = Depends(get_session)) -> str:
    """POST /cases, line correction, /analyse, POST /letter: session + CSRF only —
    the API key + X-Actor-Id path is not accepted here (SEC-21). Returns the acting
    reviewer's username."""
    reviewer, _session_row, raw_token = _resolve(request, db)
    _check_csrf(request, raw_token)
    return reviewer.username


def require_review_session(request: Request, db: Session = Depends(get_session)) -> str:
    """POST /findings/{id}/review only (SEC-12-SEC-15, SEC-17). Ordered checks:
    X-Actor-Id present -> 400; no valid session -> 401; missing/wrong CSRF -> 403;
    non-`reviewer` role -> 403. Returns the acting reviewer's username; the four-eyes
    uploader check itself happens in app.services (SEC-15)."""
    if request.headers.get(ACTOR_HEADER):
        raise HTTPException(
            status_code=400, detail="X-Actor-Id is not accepted here; the actor comes from the session",
        )
    reviewer, _session_row, raw_token = _resolve(request, db)
    _check_csrf(request, raw_token)
    if reviewer.role != "reviewer":
        raise HTTPException(status_code=403, detail="only a reviewer role may approve or reject findings")
    return reviewer.username


def require_logout_session(request: Request, db: Session = Depends(get_session)) -> tuple:
    """POST /auth/logout: session + CSRF. Returns (reviewer, session_row) for
    services.logout to revoke."""
    reviewer, session_row, raw_token = _resolve(request, db)
    _check_csrf(request, raw_token)
    return reviewer, session_row


def require_me_session(request: Request, db: Session = Depends(get_session)) -> tuple:
    """GET /auth/me: session only, no CSRF (a GET is not a state change). Returns
    (reviewer, session_row)."""
    reviewer, session_row, _raw_token = _resolve(request, db)
    return reviewer, session_row
