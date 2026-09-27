"""Seeds two synthetic reviewers and one synthetic uploader for local demo/dev use.
SYNTHETIC — display names are placeholders, never a real person. (SEC-20)

Every password comes only from SEED_PASSWORD_* environment variables (.env, SEC-08);
none is ever a literal in this file. A missing or under-12-character password raises
SeedPasswordInvalid rather than silently seeding a weak or empty-password account.
Idempotent: an existing account is left alone unless --reset-passwords is given, so
re-running this script (e.g. after a DB reset) is safe.

Layering (NFR-07): imports app.accounts, app.db and app.models only; never app.routes
or app.services.
"""
from __future__ import annotations

import argparse
import os
from dataclasses import dataclass

from dotenv import load_dotenv
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import accounts
from app.db import SessionLocal, init_db
from app.models import Reviewer

SEED_ACTOR = "seed-script"
MIN_PASSWORD_LENGTH = 12


class SeedPasswordInvalid(Exception):
    """A SEED_PASSWORD_* env var is unset or shorter than MIN_PASSWORD_LENGTH. (SEC-20)"""


@dataclass(frozen=True)
class ReviewerSeed:
    username: str
    display_name: str
    role: str
    env_var: str


ACCOUNTS = (
    ReviewerSeed("reviewer-1", "Synthetic Reviewer One", "reviewer", "SEED_PASSWORD_REVIEWER_1"),
    ReviewerSeed("reviewer-2", "Synthetic Reviewer Two", "reviewer", "SEED_PASSWORD_REVIEWER_2"),
    ReviewerSeed("uploader-1", "Synthetic Uploader One", "uploader", "SEED_PASSWORD_UPLOADER_1"),
)


def _password_for(env_var: str) -> str:
    password = os.environ.get(env_var, "")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise SeedPasswordInvalid(
            f"{env_var} is unset or shorter than {MIN_PASSWORD_LENGTH} characters; set it in .env",
        )
    return password


def seed(db: Session, *, reset_passwords: bool = False) -> list[str]:
    """Creates any missing account from ACCOUNTS; with reset_passwords, also resets an
    existing account's password/role/display_name from the environment. Returns the
    usernames actually created or reset. Raises SeedPasswordInvalid before writing
    anything if any required password is missing/too short."""
    passwords = {spec.username: _password_for(spec.env_var) for spec in ACCOUNTS}

    touched: list[str] = []
    for spec in ACCOUNTS:
        existing = db.execute(select(Reviewer).where(Reviewer.username == spec.username)).scalar_one_or_none()
        if existing is not None and not reset_passwords:
            continue
        accounts.upsert_reviewer(
            db, spec.username, spec.display_name, passwords[spec.username], spec.role, actor_id=SEED_ACTOR,
        )
        touched.append(spec.username)
    db.commit()
    return touched


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--reset-passwords", action="store_true",
        help="Reset an already-existing account's password/role/display_name from .env.",
    )
    args = parser.parse_args()

    init_db()
    db = SessionLocal()
    try:
        touched = seed(db, reset_passwords=args.reset_passwords)
    finally:
        db.close()

    if touched:
        print(f"Seeded/reset {len(touched)} account(s): {', '.join(touched)}")
    else:
        print("All accounts already exist; nothing to do (use --reset-passwords to reset).")


if __name__ == "__main__":
    main()
