"""Reviewer accounts, password hashing, and server-side sessions. (FR-32-FR-34,
SEC-16-SEC-20)

Layering (NFR-07): imports only app.models and app.db (utc_now); never app.services,
app.routes, app.llm or app.agent, so authentication never depends on the request layer
or the LLM.

Every audit event this module writes carries only a username and role — never a
password or a hash (SEC-07, SEC-20).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
from datetime import timedelta
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session as DbSession

from app.db import utc_now
from app.models import AuditEvent, LoginAttempt, Reviewer
from app.models import Session as SessionRow

COOKIE_NAME = "bs_session"

# scrypt cost parameters. Module-level so tests can monkeypatch them cheap (NFR-04)
# while production keeps them expensive; each stored hash carries its own N/r/p, so
# changing these never invalidates an existing password_hash (SEC-20).
SCRYPT_N = 2**16
SCRYPT_R = 8
SCRYPT_P = 1
SALT_BYTES = 16
_DUMMY_PASSWORD = "billshield-dummy-password-never-a-real-account"


class SessionSecretUnset(Exception):
    """SESSION_SECRET is not configured; every session operation must fail closed,
    never fall back to treating cookies as merely invalid. (SEC-16)"""


class LoginLocked(Exception):
    """Too many recent failures for this username; even a correct password is refused
    until the window elapses. (SEC-19)"""


# ---------------------------------------------------------------- env config


def _session_secret() -> bytes:
    secret = os.environ.get("SESSION_SECRET", "")
    if not secret:
        raise SessionSecretUnset()
    return secret.encode("utf-8")


def session_ttl_minutes() -> int:
    return int(os.environ.get("SESSION_TTL_MINUTES", "480"))


def login_max_failures() -> int:
    return int(os.environ.get("LOGIN_MAX_FAILURES", "5"))


def login_window_minutes() -> int:
    return int(os.environ.get("LOGIN_WINDOW_MINUTES", "15"))


def session_cookie_secure() -> bool:
    return os.environ.get("SESSION_COOKIE_SECURE", "true").strip().lower() not in ("false", "0", "")


# ---------------------------------------------------------------- password hashing (SEC-20)


def _scrypt_maxmem(n: int, r: int, p: int) -> int:
    """Enough memory for OpenSSL's scrypt at these cost parameters, plus a buffer."""
    return 128 * r * (n + p + 2) + 1024 * 1024


def hash_password(password: str) -> str:
    """`scrypt$N$r$p$<salt_b64>$<hash_b64>`, using the current module-level cost
    parameters (SEC-20)."""
    salt = os.urandom(SALT_BYTES)
    derived = hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P,
        maxmem=_scrypt_maxmem(SCRYPT_N, SCRYPT_R, SCRYPT_P),
    )
    return (
        f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}"
        f"${base64.b64encode(salt).decode('ascii')}${base64.b64encode(derived).decode('ascii')}"
    )


def verify_password(password: str, stored_hash: str) -> bool:
    """Verifies against the cost parameters embedded in `stored_hash`, not the current
    module globals, so changing SCRYPT_N never invalidates existing hashes."""
    try:
        scheme, n_s, r_s, p_s, salt_b64, hash_b64 = stored_hash.split("$")
        if scheme != "scrypt":
            return False
        n, r, p = int(n_s), int(r_s), int(p_s)
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(hash_b64)
    except (ValueError, TypeError):
        return False
    derived = hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=n, r=r, p=p, maxmem=_scrypt_maxmem(n, r, p),
    )
    return hmac.compare_digest(derived, expected)


def _dummy_hash() -> str:
    """A hash of a fixed, non-secret password, computed at the *current* cost
    parameters — so an unknown-username login costs the same as a real one (SEC-18)."""
    return hash_password(_DUMMY_PASSWORD)


# ---------------------------------------------------------------- audit (FR-28, SEC-07)


def _write_audit(
    db: DbSession, entity_type: str, entity_id: int, action: str, actor_id: str,
    new_value: Optional[dict] = None,
) -> None:
    db.add(
        AuditEvent(
            entity_type=entity_type, entity_id=entity_id, actor_id=actor_id, action=action,
            old_value=None,
            new_value=json.dumps(new_value, sort_keys=True) if new_value is not None else None,
        )
    )
    db.flush()


# ---------------------------------------------------------------- login lockout (SEC-19)


def _username_hmac(secret: bytes, normalized_username: str) -> str:
    return hmac.new(secret, normalized_username.encode("utf-8"), hashlib.sha256).hexdigest()


def _recent_failure_count(db: DbSession, username_hmac: str) -> int:
    window_start = utc_now() - timedelta(minutes=login_window_minutes())
    stmt = (
        select(func.count())
        .select_from(LoginAttempt)
        .where(
            LoginAttempt.username_hmac == username_hmac,
            LoginAttempt.succeeded.is_(False),
            LoginAttempt.created_at >= window_start,
        )
    )
    return db.execute(stmt).scalar() or 0


def is_locked_out(db: DbSession, username: str) -> bool:
    secret = _session_secret()
    normalized = (username or "").strip().lower()
    return _recent_failure_count(db, _username_hmac(secret, normalized)) >= login_max_failures()


# ---------------------------------------------------------------- authentication (FR-32, SEC-18, SEC-19)


def authenticate(db: DbSession, username: str, password: str) -> Optional[Reviewer]:
    """Returns the Reviewer on success, or None on any failure. Raises LoginLocked if
    the username is currently locked out (SEC-19) — checked before verifying the
    password, so even a correct password is refused while locked. Raises
    SessionSecretUnset if SESSION_SECRET is not configured."""
    secret = _session_secret()
    normalized = (username or "").strip().lower()
    uh = _username_hmac(secret, normalized)

    if _recent_failure_count(db, uh) >= login_max_failures():
        raise LoginLocked()

    reviewer = db.execute(select(Reviewer).where(Reviewer.username == normalized)).scalar_one_or_none()
    valid_target = reviewer if (reviewer is not None and reviewer.active) else None
    stored_hash = valid_target.password_hash if valid_target is not None else _dummy_hash()

    ok = verify_password(password or "", stored_hash)
    succeeded = bool(ok and valid_target is not None)

    db.add(LoginAttempt(username_hmac=uh, succeeded=succeeded))
    db.flush()
    return valid_target if succeeded else None


# ---------------------------------------------------------------- sessions (FR-32-FR-34, SEC-16, SEC-17)


def sign_cookie(raw_token: str) -> str:
    secret = _session_secret()
    sig = hmac.new(secret, f"session:{raw_token}".encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{raw_token}.{sig}"


def unsign_cookie(cookie_value: Optional[str]) -> Optional[str]:
    """Returns the raw token if the cookie's signature is valid, else None. Malformed
    input returns None; only a missing SESSION_SECRET raises."""
    secret = _session_secret()
    if not cookie_value or "." not in cookie_value:
        return None
    raw_token, _, sig = cookie_value.rpartition(".")
    if not raw_token or not sig:
        return None
    expected = hmac.new(secret, f"session:{raw_token}".encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return None
    return raw_token


def csrf_token_for(raw_token: str) -> str:
    secret = _session_secret()
    return hmac.new(secret, f"csrf:{raw_token}".encode("utf-8"), hashlib.sha256).hexdigest()


def create_session(db: DbSession, reviewer: Reviewer) -> tuple[str, SessionRow]:
    """Issues a new session; returns (raw_token, session_row). The raw token is never
    stored — only its sha256 (`token_hash`, SEC-16)."""
    raw_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    expires_at = utc_now() + timedelta(minutes=session_ttl_minutes())
    session_row = SessionRow(token_hash=token_hash, reviewer_id=reviewer.id, expires_at=expires_at)
    db.add(session_row)
    db.flush()
    _write_audit(db, "session", session_row.id, "login", reviewer.username, {"username": reviewer.username})
    return raw_token, session_row


def resolve_session(db: DbSession, cookie_value: Optional[str]) -> Optional[tuple[Reviewer, SessionRow, str]]:
    """Validates the signed cookie, looks up the live session row, and returns
    (reviewer, session_row, raw_token) — or None if the cookie is missing, malformed,
    unknown, revoked, expired, or its reviewer is inactive (SEC-16)."""
    raw_token = unsign_cookie(cookie_value)
    if raw_token is None:
        return None
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    session_row = db.execute(select(SessionRow).where(SessionRow.token_hash == token_hash)).scalar_one_or_none()
    if session_row is None or session_row.revoked_at is not None:
        return None
    if session_row.expires_at <= utc_now():
        return None
    reviewer = db.get(Reviewer, session_row.reviewer_id)
    if reviewer is None or not reviewer.active:
        return None
    return reviewer, session_row, raw_token


def revoke_session(db: DbSession, session_row: SessionRow, actor_id: str) -> None:
    session_row.revoked_at = utc_now()
    db.flush()
    _write_audit(db, "session", session_row.id, "logout", actor_id, {"username": actor_id})


# ---------------------------------------------------------------- reviewer management (SEC-20)


def upsert_reviewer(
    db: DbSession, username: str, display_name: str, password: str, role: str,
    actor_id: str = "system", active: bool = True,
) -> Reviewer:
    """Creates a reviewer, or resets an existing one's password/role/display_name.
    Used only by scripts/seed_reviewers.py in Phase A."""
    normalized = username.strip().lower()
    existing = db.execute(select(Reviewer).where(Reviewer.username == normalized)).scalar_one_or_none()
    password_hash = hash_password(password)
    if existing is not None:
        existing.display_name = display_name
        existing.password_hash = password_hash
        existing.role = role
        existing.active = active
        db.flush()
        _write_audit(db, "reviewer", existing.id, "password_reset", actor_id, {"username": normalized, "role": role})
        return existing
    reviewer = Reviewer(
        username=normalized, display_name=display_name, password_hash=password_hash, role=role, active=active,
    )
    db.add(reviewer)
    db.flush()
    _write_audit(db, "reviewer", reviewer.id, "create", actor_id, {"username": normalized, "role": role})
    return reviewer


def is_reserved_actor(db: DbSession, actor_id: Optional[str]) -> bool:
    """True if `actor_id` names an existing reviewer — used only to guard the
    /admin/* API-key + X-Actor-Id path against impersonating a real reviewer identity."""
    normalized = (actor_id or "").strip().lower()
    if not normalized:
        return False
    return db.execute(select(Reviewer.id).where(Reviewer.username == normalized)).first() is not None
