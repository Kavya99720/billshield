"""Idempotently load samples/references/ into the DB through the FR-26 admin loaders.

Never writes to the database directly: every rate table and policy is loaded via
app.services.load_rate_table_csv / load_policy_document, so each load gets the same
audit trail (FR-28) and validation as a real POST /admin/rate-tables or
POST /admin/policies call. A table or policy already loaded (same scheme, source_file
and effective_from) is skipped, so re-running this script is a no-op. Prints counts
only, never file text (SEC-07). (FR-26)

Layering (NFR-07): imports app.db, app.services and app.models only; never app.routes.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import services
from app.db import SessionLocal, init_db
from app.models import Policy, RateTable

REPO_ROOT = Path(__file__).resolve().parent.parent
REFERENCES = REPO_ROOT / "samples" / "references"

SEED_ACTOR = "seed-script"
EFFECTIVE_FROM = date(2026, 1, 1)
EFFECTIVE_TO = date(2026, 12, 31)


@dataclass(frozen=True)
class RateTableSeed:
    scheme: str
    csv_file: str


@dataclass(frozen=True)
class PolicySeed:
    scheme: str
    doc_file: str
    limits_file: Optional[str] = None


RATE_TABLES: tuple[RateTableSeed, ...] = (
    RateTableSeed("PMJAY", "pmjay_rates.csv"),
    RateTableSeed("CGHS", "cghs_rates.csv"),
    RateTableSeed("PRIVATE", "private_rates.csv"),
)

POLICIES: tuple[PolicySeed, ...] = (
    PolicySeed("PRIVATE", "policy_private_gold.md", "policy_private_gold.limits.json"),
    PolicySeed("PMJAY", "policy_pmjay.md"),
    PolicySeed("CGHS", "policy_cghs.md"),
)


@dataclass
class SeedCounts:
    tables_loaded: int = 0
    tables_skipped: int = 0
    policies_loaded: int = 0
    policies_skipped: int = 0
    entry_count: int = 0
    chunk_count: int = 0
    loaded_names: list[str] = field(default_factory=list)
    skipped_names: list[str] = field(default_factory=list)


def _rate_table_exists(db: Session, scheme: str, source_file: str, effective_from: date) -> bool:
    stmt = select(RateTable).where(
        RateTable.scheme == scheme,
        RateTable.source_file == source_file,
        RateTable.effective_from == effective_from,
    )
    return db.scalars(stmt).first() is not None


def _policy_exists(db: Session, scheme: str, source_file: str, effective_from: date) -> bool:
    stmt = select(Policy).where(
        Policy.scheme == scheme,
        Policy.source_file == source_file,
        Policy.effective_from == effective_from,
    )
    return db.scalars(stmt).first() is not None


def seed(db: Session, root: Path = REFERENCES) -> SeedCounts:
    """Load every rate table and policy in RATE_TABLES/POLICIES, skipping any already
    present for the same (scheme, source_file, effective_from). (FR-26)"""
    counts = SeedCounts()

    for spec in RATE_TABLES:
        if _rate_table_exists(db, spec.scheme, spec.csv_file, EFFECTIVE_FROM):
            counts.tables_skipped += 1
            counts.skipped_names.append(spec.csv_file)
            continue
        csv_text = (root / spec.csv_file).read_text(encoding="utf-8")
        _table, entry_count = services.load_rate_table_csv(
            db, csv_text, spec.scheme, EFFECTIVE_FROM, EFFECTIVE_TO, spec.csv_file, SEED_ACTOR,
        )
        counts.tables_loaded += 1
        counts.entry_count += entry_count
        counts.loaded_names.append(spec.csv_file)

    for spec in POLICIES:
        if _policy_exists(db, spec.scheme, spec.doc_file, EFFECTIVE_FROM):
            counts.policies_skipped += 1
            counts.skipped_names.append(spec.doc_file)
            continue
        text = (root / spec.doc_file).read_text(encoding="utf-8")
        limits = None
        if spec.limits_file:
            limits = json.loads((root / spec.limits_file).read_text(encoding="utf-8"))["limits"]
        _policy, chunk_count = services.load_policy_document(
            db, text, spec.scheme, EFFECTIVE_FROM, EFFECTIVE_TO, spec.doc_file, SEED_ACTOR, limits=limits,
        )
        counts.policies_loaded += 1
        counts.chunk_count += chunk_count
        counts.loaded_names.append(spec.doc_file)

    return counts


def main() -> None:
    init_db()
    db = SessionLocal()
    try:
        counts = seed(db)
    finally:
        db.close()
    print(
        f"rate tables: {counts.tables_loaded} loaded, {counts.tables_skipped} skipped "
        f"({counts.entry_count} entries)"
    )
    print(
        f"policies: {counts.policies_loaded} loaded, {counts.policies_skipped} skipped "
        f"({counts.chunk_count} chunks)"
    )


if __name__ == "__main__":
    main()
