"""Two-pass PHI masking. (SEC-02, FR-18)

Layering (NFR-07): this module imports only app.models and sqlalchemy.orm.Session,
never app.db, app.llm or app.agent. Together with app/letters.py, this is the only
module allowed to read case_identity (SEC-11) — via load_identity() below.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Iterator, List, Optional, Pattern, Sequence, Tuple

from sqlalchemy.orm import Session

from app.models import CaseIdentity

TOKEN_PATIENT = "[PATIENT]"
TOKEN_UHID = "[UHID]"
TOKEN_PHONE = "[PHONE]"
TOKEN_AADHAAR = "[AADHAAR]"
TOKEN_EMAIL = "[EMAIL]"
TOKEN_ADDRESS = "[ADDRESS]"
TOKEN_DATE = "[DATE]"

_MIN_NAME_PART_LEN = 3

# A single name part is never masked when it is also one of these common English
# words: masking it would blind the SEC-03 outbound guard to any agent/system-prompt
# text that happens to use the word (e.g. "one", "test"), a false-positive PHI hit
# unrelated to the actual patient. The full name is still always masked in full
# (see _pass1_patterns below), and every other identity field is unaffected.
_COMMON_ENGLISH_WORDS = frozenset({
    "one", "two", "test", "patient", "will", "may", "rose", "hope", "grace",
    "joy", "king", "bill", "hall", "june", "victor", "grant", "art",
    "bud", "faith", "summer",
})

_DATE_FORMATS = (
    "%d/%m/%Y",
    "%d-%m-%Y",
    "%Y-%m-%d",
    "%d %B %Y",
    "%B %d, %Y",
    "%d %b %Y",
    "%b %d, %Y",
)

_AADHAAR_RE = re.compile(r"(?<!\d)\d{4}[\s-]?\d{4}[\s-]?\d{4}(?!\d)")
_PHONE_RE = re.compile(r"(?<!\d)(?:\+91[\s-]?|91[\s-]?|0)?[6-9]\d{9}(?!\d)")
_EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+\.[A-Za-z]{2,}\b")
_UHID_RE = re.compile(r"\bUHID[:\s-]*[A-Za-z0-9-]{4,}\b", re.IGNORECASE)

_PASS2_PATTERNS: Tuple[Tuple[str, Pattern, str], ...] = (
    ("AADHAAR", _AADHAAR_RE, TOKEN_AADHAAR),
    ("PHONE", _PHONE_RE, TOKEN_PHONE),
    ("EMAIL", _EMAIL_RE, TOKEN_EMAIL),
    ("UHID", _UHID_RE, TOKEN_UHID),
)


def load_identity(db: Session, case_id: int) -> Optional[CaseIdentity]:
    """One of the two functions in this module that reads case_identity (SEC-11)."""
    return db.get(CaseIdentity, case_id)


def store_identity(db: Session, case_id: int, identity: object) -> None:
    """Write the case's identity row. The only writer of `case_identity` anywhere in the
    app, called once by `services.create_case` at upload (FR-01, SEC-11).

    `identity` is duck-typed (e.g. `extract.IdentityFields`) so this module need not
    import `app.extract` and keeps the NFR-07 layering acyclic: it reads
    patient_name/uhid/phone/aadhaar/address/date_of_birth attributes, defaulting each
    to None. A row is written only when at least one field is present; `patient_name`
    defaults to "" (not None, which the column disallows) when the name itself is
    missing but another field is present.
    """
    fields = {
        "uhid": getattr(identity, "uhid", None),
        "phone": getattr(identity, "phone", None),
        "aadhaar": getattr(identity, "aadhaar", None),
        "address": getattr(identity, "address", None),
        "date_of_birth": getattr(identity, "date_of_birth", None),
    }
    patient_name = getattr(identity, "patient_name", None)
    if patient_name is None and not any(fields.values()):
        return
    db.add(CaseIdentity(case_id=case_id, patient_name=patient_name or "", **fields))


def _literal_pattern(value: str) -> Pattern:
    return re.compile(re.escape(value), re.IGNORECASE)


def _bounded_literal_pattern(value: str) -> Pattern:
    """Word-bounded literal match, so a name part like "Ram" never matches inside
    "Pramod" or "program". A doctor who happens to share the patient's surname
    may still be over-masked as a side effect of this — accepted as the safer
    failure mode (SEC-02).

    Uses look-arounds, not \\b: \\b fails when the value itself starts or ends with a
    non-word character (an address ending in "." or ")"), which would leave that PHI
    unmasked and invisible to the SEC-03 outbound guard."""
    return re.compile(rf"(?<!\w){re.escape(value)}(?!\w)", re.IGNORECASE)


def _flexible_digit_pattern(digits: str) -> Pattern:
    """Match `digits` with an optional space or dash between any two digits,
    so a known number is found regardless of how it's grouped ("any spacing")."""
    body = r"[\s-]?".join(re.escape(d) for d in digits)
    return re.compile(body)


def _value_pattern(value: str) -> Pattern:
    return _flexible_digit_pattern(value) if value.isdigit() else _literal_pattern(value)


def _pass1_patterns(identity: Optional[CaseIdentity]) -> Iterator[Tuple[str, Pattern, str]]:
    """Yield (kind, pattern, token) for every known case_identity value. (SEC-02 pass 1)"""
    if identity is None:
        return

    if identity.patient_name:
        yield ("PATIENT", _bounded_literal_pattern(identity.patient_name), TOKEN_PATIENT)
        for part in identity.patient_name.split():
            if len(part) >= _MIN_NAME_PART_LEN and part.lower() not in _COMMON_ENGLISH_WORDS:
                yield ("PATIENT", _bounded_literal_pattern(part), TOKEN_PATIENT)

    if identity.uhid:
        yield ("UHID", _value_pattern(identity.uhid), TOKEN_UHID)
    if identity.phone:
        yield ("PHONE", _value_pattern(identity.phone), TOKEN_PHONE)
    if identity.aadhaar:
        yield ("AADHAAR", _value_pattern(identity.aadhaar), TOKEN_AADHAAR)
    if identity.address:
        yield ("ADDRESS", _bounded_literal_pattern(identity.address), TOKEN_ADDRESS)

    if identity.date_of_birth:
        for fmt in _DATE_FORMATS:
            formatted = identity.date_of_birth.strftime(fmt)
            yield ("DATE", _literal_pattern(formatted), TOKEN_DATE)


def mask_text(text: str, identity: Optional[CaseIdentity]) -> str:
    """Two-pass PHI masking: known case_identity values, then generic PHI patterns.

    Doctor and hospital names are never in case_identity, so neither pass can
    match them — they are left as-is (SEC-02). Name-part and address matches
    are word-bounded so "Ram" never matches inside "Pramod"/"program"; if a
    doctor happens to share the patient's surname, that doctor's name is
    over-masked too, which is accepted as the safer failure mode.
    """
    for _, pattern, token in _pass1_patterns(identity):
        text = pattern.sub(token, text)
    for _, pattern, token in _PASS2_PATTERNS:
        text = pattern.sub(token, text)
    return text


def scan(text: str, identity: Optional[CaseIdentity]) -> List[str]:
    """Which PHI kinds are still present, unmasked, in text. [] when clean.

    Used by the app/llm.py outbound guard (SEC-03) to block a payload before
    it leaves the process.
    """
    found: List[str] = []
    for kind, pattern, _ in _pass1_patterns(identity):
        if kind not in found and pattern.search(text):
            found.append(kind)
    for kind, pattern, _ in _PASS2_PATTERNS:
        if kind not in found and pattern.search(text):
            found.append(kind)
    return found


def dates_to_day_offsets(dates: Sequence[date], admission_date: date) -> List[str]:
    """Exact dates become day offsets relative to admission_date. (SEC-02)"""
    return [f"day {(d - admission_date).days + 1}" for d in dates]
