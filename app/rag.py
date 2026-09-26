"""Exact rate lookup, policy chunking and BM25 policy-clause search. (FR-05, FR-06, FR-26)

Layering (NFR-07): imports only app.models from app/; never llm, agent or routes.
Design: docs/adr/0002-exact-rate-lookup-bm25-for-policy-only.md.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from datetime import date
from typing import NamedTuple, Optional

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.models import Policy, PolicyChunk, RateEntry, RateTable

MAX_CHUNK_WORDS = 200
MAX_CHUNK_CHARS = 1500

BM25_K1 = 1.5
BM25_B = 0.75

STOP_WORDS = frozenset(
    "a an and are as at be by for from in is it of on or that the this to was were will with".split()
)

_HEADING_RE = re.compile(r"^#{1,6}\s+")
_TOKEN_RE = re.compile(r"[a-z0-9]+")
_WORD_RE = re.compile(r"\S+")


class PolicyHit(NamedTuple):
    chunk_id: int
    section: Optional[str]
    version: str
    text: str
    score: float


def lookup_rate(db: Session, scheme: str, code: str, on_date: date) -> Optional[RateEntry]:
    """Exact, case-sensitive code match in the scheme's rate table effective on `on_date`;
    never fuzzy, substring or embedding-based. Returns None when nothing matches. (FR-05)"""
    stmt = (
        select(RateEntry)
        .join(RateTable)
        .where(
            RateTable.scheme == scheme,
            RateEntry.code == code,
            RateTable.effective_from <= on_date,
            or_(RateTable.effective_to.is_(None), RateTable.effective_to >= on_date),
            RateEntry.effective_from <= on_date,
            or_(RateEntry.effective_to.is_(None), RateEntry.effective_to >= on_date),
        )
        # overlapping versions are a data error; this only makes the answer stable
        .order_by(
            RateTable.effective_from.desc(), RateEntry.effective_from.desc(), RateEntry.id.desc()
        )
        .limit(1)
    )
    return db.scalars(stmt).first()


def _word_count(text: str) -> int:
    return len(text.split())


def _split_long_paragraph(paragraph: str, prefix: str) -> list[str]:
    """Split one oversized paragraph at whitespace by slicing, so each piece stays verbatim."""
    pieces: list[str] = []
    start = end = None
    count = 0
    for match in _WORD_RE.finditer(paragraph):
        if start is None:
            start, end, count = match.start(), match.end(), 1
            continue
        too_many_words = count + 1 > MAX_CHUNK_WORDS
        too_long = len(prefix) + (match.end() - start) > MAX_CHUNK_CHARS
        if too_many_words or too_long:
            pieces.append(paragraph[start:end])
            start, count = match.start(), 0
        end = match.end()
        count += 1
    if start is not None:
        pieces.append(paragraph[start:end])
    return pieces


def _parse_sections(text: str) -> list[tuple[Optional[str], Optional[str], list[str]]]:
    """Return (heading_line, section_name, paragraphs) per markdown section, in order."""
    sections: list[tuple[Optional[str], Optional[str], list[str]]] = [(None, None, [])]
    buffer: list[str] = []

    def end_paragraph() -> None:
        if buffer:
            sections[-1][2].append("\n".join(buffer))
            buffer.clear()

    for line in text.splitlines():
        if _HEADING_RE.match(line):
            end_paragraph()
            heading = line.strip()
            sections.append((heading, _HEADING_RE.sub("", heading).strip(), []))
        elif line.strip():
            buffer.append(line)
        else:
            end_paragraph()
    end_paragraph()
    return [s for s in sections if s[2]]


def chunk_policy(text: str) -> list[tuple[Optional[str], int, str]]:
    """Split policy text into (section, chunk_index, text) chunks for BM25 at load time.

    Chunks never cross a markdown heading and are prefixed with their heading line.
    Paragraphs are packed greedily to at most 200 words (body) and 1500 chars (whole chunk),
    so a chunk falls below the 120-word target only at a section end or when the next
    paragraph would not fit. Text is kept verbatim for citations (FR-27). (FR-26)
    """
    chunks: list[tuple[Optional[str], int, str]] = []

    for heading, section, paragraphs in _parse_sections(text):
        prefix = f"{heading}\n\n" if heading else ""
        current: list[str] = []

        def flush() -> None:
            if current:
                chunks.append((section, len(chunks), prefix + "\n\n".join(current)))
                current.clear()

        for paragraph in paragraphs:
            oversized = (
                _word_count(paragraph) > MAX_CHUNK_WORDS
                or len(prefix) + len(paragraph) > MAX_CHUNK_CHARS
            )
            pieces = _split_long_paragraph(paragraph, prefix) if oversized else [paragraph]
            for piece in pieces:
                candidate = current + [piece]
                body = "\n\n".join(candidate)
                if current and (
                    _word_count(body) > MAX_CHUNK_WORDS
                    or len(prefix) + len(body) > MAX_CHUNK_CHARS
                ):
                    flush()
                current.append(piece)
        flush()

    return chunks


def _tokenize(text: str) -> list[str]:
    return [t for t in _TOKEN_RE.findall(text.lower()) if t not in STOP_WORDS]


def search_policy(
    db: Session, policy_id: int, scheme: str, on_date: date, query: str, k: int = 3
) -> list[PolicyHit]:
    """BM25 (k1=1.5, b=0.75) over chunks of one policy, only if that policy matches `scheme`
    and its effective dates cover `on_date`. Score-0 chunks are never returned; ties are
    broken by chunk_id ascending. (FR-06)"""
    query_terms = set(_tokenize(query))
    if not query_terms:
        return []

    rows = db.execute(
        select(PolicyChunk.id, PolicyChunk.section, PolicyChunk.text, Policy.version)
        .join(Policy)
        .where(
            Policy.id == policy_id,
            Policy.scheme == scheme,
            Policy.effective_from <= on_date,
            or_(Policy.effective_to.is_(None), Policy.effective_to >= on_date),
        )
    ).all()
    if not rows:
        return []

    term_counts = [Counter(_tokenize(row.text)) for row in rows]
    n_docs = len(rows)
    avgdl = sum(sum(tc.values()) for tc in term_counts) / n_docs or 1.0
    doc_freq = Counter(term for tc in term_counts for term in tc)

    # Lucene IDF stays positive on tiny corpora, where the classic form hits zero or below
    idf = {
        term: math.log(1 + (n_docs - doc_freq[term] + 0.5) / (doc_freq[term] + 0.5))
        for term in query_terms
    }

    hits: list[PolicyHit] = []
    for row, tc in zip(rows, term_counts):
        doc_len = sum(tc.values())
        score = 0.0
        for term in query_terms:
            tf = tc.get(term, 0)
            if tf:
                norm = BM25_K1 * (1 - BM25_B + BM25_B * doc_len / avgdl)
                score += idf[term] * tf * (BM25_K1 + 1) / (tf + norm)
        if score > 0:
            hits.append(PolicyHit(row.id, row.section, row.version, row.text, score))

    hits.sort(key=lambda h: (-h.score, h.chunk_id))
    return hits[:k]
