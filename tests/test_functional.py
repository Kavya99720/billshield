"""SPEC §13 functional tests (fake LLM only, offline; NFR-02). All data is SYNTHETIC."""
from datetime import date

from app.models import Policy, PolicyChunk, RateEntry, RateTable
from app.rag import chunk_policy, lookup_rate, search_policy


def _rate_table(session, scheme: str, amount_paise: int) -> RateEntry:
    table = RateTable(
        scheme=scheme,
        name=f"SYNTHETIC {scheme} rates",
        version="2026.1",
        effective_from=date(2026, 1, 1),
        effective_to=date(2026, 12, 31),
        source_file=f"synthetic_{scheme.lower()}.csv",
    )
    session.add(table)
    session.flush()
    entry = RateEntry(
        rate_table_id=table.id,
        code="SG039A",
        name="Laparoscopic cholecystectomy",
        amount_paise=amount_paise,
        effective_from=date(2026, 1, 1),
        effective_to=date(2026, 12, 31),
    )
    session.add(entry)
    session.commit()
    return entry


def _load_policy(session, title: str, text: str) -> Policy:
    policy = Policy(
        scheme="PRIVATE",
        title=title,
        version="v1",
        effective_from=date(2026, 1, 1),
        effective_to=date(2026, 12, 31),
        source_file=f"{title}.md",
    )
    session.add(policy)
    session.flush()
    for section, index, chunk_text in chunk_policy(text):
        session.add(
            PolicyChunk(policy_id=policy.id, section=section, chunk_index=index, text=chunk_text)
        )
    session.commit()
    return policy


def test_fr05_rate_lookup_is_exact_code_match(db_session):
    pmjay = _rate_table(db_session, "PMJAY", 2_250_000)
    cghs = _rate_table(db_session, "CGHS", 1_800_000)
    on = date(2026, 6, 1)

    assert lookup_rate(db_session, "PMJAY", "SG039A", on).id == pmjay.id

    for near_miss in ("SG039", "sg039a", "SG039A ", "SG039B"):
        assert lookup_rate(db_session, "PMJAY", near_miss, on) is None

    assert lookup_rate(db_session, "PMJAY", "SG039A", date(2025, 12, 31)) is None
    assert lookup_rate(db_session, "PMJAY", "SG039A", date(2027, 1, 1)) is None

    assert lookup_rate(db_session, "CGHS", "SG039A", on).id == cghs.id


POLICY_A = """# SYNTHETIC Policy A

## Room rent
Room rent cap is one percent of the sum insured per day.

## Exclusions
Cosmetic procedures and dental treatment are not payable.
"""

POLICY_B = """# SYNTHETIC Policy B

## Room rent
Room rent cap is two percent of the sum insured per day. Room rent above the cap is not payable.

## Exclusions
Cosmetic procedures, spectacles and hearing aids are excluded.
"""


def test_fr06_policy_search_scoped_to_case_doc(db_session):
    policy_a = _load_policy(db_session, "policy_a", POLICY_A)
    policy_b = _load_policy(db_session, "policy_b", POLICY_B)
    b_chunk_ids = {c.id for c in policy_b.policy_chunks}
    on = date(2026, 6, 1)

    hits = search_policy(db_session, policy_a.id, "PRIVATE", on, "room rent cap")
    assert hits
    assert all(h.chunk_id not in b_chunk_ids for h in hits)
    assert {h.chunk_id for h in hits} <= {c.id for c in policy_a.policy_chunks}
    assert hits[0].section == "Room rent"
    assert hits[0].version == "v1"

    assert search_policy(db_session, policy_a.id, "PRIVATE", on, "xylophone") == []
    assert search_policy(db_session, policy_a.id, "CGHS", on, "room rent cap") == []
    assert search_policy(db_session, policy_a.id, "PRIVATE", date(2027, 1, 1), "room rent cap") == []
