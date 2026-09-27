"""API-key check and the X-Actor-Id dependency. (SEC-01)

Layering (NFR-07): imports only stdlib and fastapi; never app.db, app.models or any
other app/ module.
"""
from __future__ import annotations

import hmac
import os

from fastapi import Header, HTTPException

API_KEY_ENV_VAR = "BILLSHIELD_API_KEY"
API_KEY_HEADER = "X-API-Key"
ACTOR_HEADER = "X-Actor-Id"


def require_api_key(x_api_key: str | None = Header(default=None, alias=API_KEY_HEADER)) -> None:
    """Every endpoint but /health depends on this. Fails closed: an unset or empty
    configured key, or a missing/wrong header, is 401 (SEC-01)."""
    configured = os.environ.get(API_KEY_ENV_VAR, "")
    if not configured or not x_api_key or not hmac.compare_digest(x_api_key, configured):
        raise HTTPException(status_code=401, detail="invalid or missing API key")


def require_actor(x_actor_id: str | None = Header(default=None, alias=ACTOR_HEADER)) -> str:
    """Every write endpoint depends on this in addition to require_api_key. A missing or
    blank X-Actor-Id is 400 (SEC-01)."""
    if not x_actor_id or not x_actor_id.strip():
        raise HTTPException(status_code=400, detail="X-Actor-Id header is required")
    return x_actor_id
