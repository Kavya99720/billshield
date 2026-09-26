"""Unit tests for app/rag.py chunking and BM25 ranking (FR-06, FR-26). All data is SYNTHETIC.

The reserved §13 tests for FR-05/FR-06 live in tests/test_functional.py.
"""
from datetime import date

from app.models import Policy, PolicyChunk
from app.rag import MAX_CHUNK_CHARS, MAX_CHUNK_WORDS, chunk_policy, search_policy


def _paragraph(word: str, n: int) -> str:
    return " ".join(f"{word}{i}" for i in range(n))


def _doc() -> str:
    return "\n\n".join(
        [
            "# SYNTHETIC Policy",
            "## Exclusions",
            _paragraph("excl", 90),
            _paragraph("more", 90),
            _paragraph("tail", 90),
            "## Room rent",
            _paragraph("room", 40),
        ]
    )


def test_fr26_chunks_respect_limits_and_headings():
    chunks = chunk_policy(_doc())

    assert [c[1] for c in chunks] == list(range(len(chunks)))
    for section, _, text in chunks:
        heading, body = text.split("\n\n", 1)
        assert heading == f"## {section}"
        assert len(body.split()) <= MAX_CHUNK_WORDS
        assert len(text) <= MAX_CHUNK_CHARS

    sections = [c[0] for c in chunks]
    assert sections == ["Exclusions", "Exclusions", "Room rent"]
    assert "room0" not in "".join(t for s, _, t in chunks if s == "Exclusions")


def test_fr26_chunk_text_is_verbatim():
    doc = _doc()
    chunks = chunk_policy(doc)
    bodies = [c[2].split("\n\n", 1)[1] for c in chunks if c[0] == "Exclusions"]
    expected = "\n\n".join([_paragraph("excl", 90), _paragraph("more", 90), _paragraph("tail", 90)])
    assert "\n\n".join(bodies) == expected


def test_fr26_oversized_paragraph_split_verbatim():
    long_para = _paragraph("w", 450)
    chunks = chunk_policy(f"## Long\n\n{long_para}")

    assert len(chunks) == 3
    for _, _, text in chunks:
        body = text.split("\n\n", 1)[1]
        assert body in long_para
        assert len(body.split()) <= MAX_CHUNK_WORDS
        assert len(text) <= MAX_CHUNK_CHARS


def test_fr06_ties_by_chunk_id_and_no_zero_scores(db_session):
    policy = Policy(
        scheme="PRIVATE",
        title="SYNTHETIC",
        version="v1",
        effective_from=date(2026, 1, 1),
        source_file="synthetic.md",
    )
    db_session.add(policy)
    db_session.flush()
    for index, text in enumerate(["dental exclusion", "unrelated clause", "dental exclusion"]):
        db_session.add(
            PolicyChunk(policy_id=policy.id, section="S", chunk_index=index, text=text)
        )
    db_session.commit()

    hits = search_policy(db_session, policy.id, "PRIVATE", date(2026, 6, 1), "dental", k=5)

    assert len(hits) == 2
    assert hits[0].score == hits[1].score > 0
    assert hits[0].chunk_id < hits[1].chunk_id
    assert "unrelated clause" not in [h.text for h in hits]
