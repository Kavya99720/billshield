"""Bill extraction: structured JSON or text-based PDF → header, lines and identity. (FR-02)

Deterministic parsing first; the LLM fallback runs only when no line table is found, and
its output is converted to paise by this module, never by the model (AI-05). The caller
stores identity in case_identity only and runs the FR-03 gate (rules.check_arithmetic).

Layering (NFR-07): imports only app.llm and app.models from app/ (plus pydantic, pypdf).
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, StrictStr
from pypdf import PdfReader

from app.llm import Provider, call_llm
from app.models import CATEGORIES, SCHEMES


class ExtractionError(Exception):
    """Extraction failed; carries only an error_code, never bill text. (FR-02, SEC-07)"""

    def __init__(self, error_code: str) -> None:
        super().__init__(error_code)
        self.error_code = error_code


@dataclass(frozen=True)
class BillHeader:
    scheme: str
    admission_date: date
    discharge_date: date
    bill_total_paise: int
    package_code: Optional[str]


@dataclass(frozen=True)
class IdentityFields:
    """Patient identity, kept apart from header and lines; attribute names match
    CaseIdentity so llm.call_llm's outbound guard can scan against it. (FR-02, SEC-03)"""

    patient_name: Optional[str] = None
    uhid: Optional[str] = None
    phone: Optional[str] = None
    aadhaar: Optional[str] = None
    address: Optional[str] = None
    date_of_birth: Optional[date] = None


@dataclass(frozen=True)
class ExtractedLine:
    line_no: int
    description: str
    code: Optional[str]
    quantity: int
    rate_paise: int
    amount_paise: int
    service_date: date
    category: Optional[str]


@dataclass(frozen=True)
class ExtractedBill:
    header: BillHeader
    lines: list[ExtractedLine]
    identity: IdentityFields
    method: str  # "json" | "pdf" | "llm_fallback"


# ---------------------------------------------------------------- money and category

_CURRENCY_RE = re.compile(r"^(?:₹|rs\.?|inr)\s*", re.IGNORECASE)
_RUPEES_RE = re.compile(r"^(\d+)(?:\.(\d{1,2}))?$")


def rupees_to_paise(text: str) -> int:
    """"1,250.50" → 125050, by string arithmetic only, never float. (FR-02, ADR 0001)"""
    cleaned = _CURRENCY_RE.sub("", text.strip()).replace(",", "").strip()
    match = _RUPEES_RE.match(cleaned)
    if not match:
        raise ExtractionError("invalid_amount")
    whole, frac = match.group(1), match.group(2) or ""
    return int(whole) * 100 + int(frac.ljust(2, "0"))


# Fixed keyword map, first match wins; section header takes precedence over item code. (FR-02)
_SECTION_KEYWORDS: tuple[tuple[str, str], ...] = (
    ("implant", r"\bimplants?\b"),
    ("consumable", r"\bconsumables?\b"),
    ("medicine", r"\bpharmacy\b|\bmedicines?\b|\bdrugs?\b"),
    ("investigation", r"\binvestigations?\b|\blab(oratory)?\b|\bpathology\b|\bradiology\b"),
    ("nursing", r"\bnursing\b"),
    ("doctor_fee", r"\bdoctors?\b|\bconsultations?\b|\bsurgeons?\b|\bvisits?\b"),
    ("room", r"\brooms?\b|\bward\b|\bbeds?\b"),
    ("ot", r"\bot\b|\boperation theatre\b|\bsurgery\b|\bprocedures?\b"),
    ("other", r"\bother\b"),
)
_SECTION_RES = tuple((cat, re.compile(p, re.IGNORECASE)) for cat, p in _SECTION_KEYWORDS)

_CODE_PREFIXES = {
    "RM": "room",
    "DOC": "doctor_fee",
    "NUR": "nursing",
    "OT": "ot",
    "INV": "investigation",
    "MED": "medicine",
    "IMP": "implant",
    "CON": "consumable",
}
_CODE_PREFIX_RE = re.compile(rf"^({'|'.join(_CODE_PREFIXES)})[-\d]")

assert {c for c, _ in _SECTION_KEYWORDS} | set(_CODE_PREFIXES.values()) <= set(CATEGORIES)


def categorise(section: Optional[str], code: Optional[str]) -> Optional[str]:
    """Category from the section header, else the item-code prefix, else None. (FR-02)"""
    if section:
        for category, pattern in _SECTION_RES:
            if pattern.search(section):
                return category
    if code:
        match = _CODE_PREFIX_RE.match(code)
        if match:
            return _CODE_PREFIXES[match.group(1)]
    return None


# ---------------------------------------------------------------- JSON path


def _paise_field(value: Any) -> int:
    if type(value) is not int or value < 0:
        raise ExtractionError("invalid_json_bill")
    return value


def _date_field(value: Any) -> date:
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        raise ExtractionError("invalid_json_bill") from None


def _optional_str(value: Any) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ExtractionError("invalid_json_bill")
    return value.strip() or None


def extract_json(data: dict) -> ExtractedBill:
    """Structured JSON bill mapped directly; paise fields must already be integers. (FR-02)"""
    try:
        header, lines = data["header"], data["lines"]
        scheme = header["scheme"]
        if scheme not in SCHEMES:
            raise ExtractionError("invalid_json_bill")
        bill_header = BillHeader(
            scheme=scheme,
            admission_date=_date_field(header["admission_date"]),
            discharge_date=_date_field(header["discharge_date"]),
            bill_total_paise=_paise_field(header["bill_total_paise"]),
            package_code=_optional_str(header.get("package_code")),
        )
        dob = header.get("date_of_birth")
        identity = IdentityFields(
            patient_name=_optional_str(header.get("patient_name")),
            uhid=_optional_str(header.get("uhid")),
            phone=_optional_str(header.get("phone")),
            aadhaar=_optional_str(header.get("aadhaar")),
            address=_optional_str(header.get("address")),
            date_of_birth=_date_field(dob) if dob is not None else None,
        )
        extracted = []
        for raw in lines:
            quantity = raw["quantity"]
            if type(quantity) is not int or quantity <= 0:
                raise ExtractionError("invalid_json_bill")
            code = _optional_str(raw.get("code"))
            extracted.append(
                ExtractedLine(
                    line_no=_paise_field(raw["line_no"]),
                    description=str(raw["description"]).strip(),
                    code=code,
                    quantity=quantity,
                    rate_paise=_paise_field(raw["rate_paise"]),
                    amount_paise=_paise_field(raw["amount_paise"]),
                    service_date=_date_field(raw["service_date"]),
                    category=categorise(_optional_str(raw.get("section")), code),
                )
            )
    except (KeyError, TypeError):
        raise ExtractionError("invalid_json_bill") from None
    if not extracted:
        raise ExtractionError("invalid_json_bill")
    return ExtractedBill(bill_header, extracted, identity, "json")


# ---------------------------------------------------------------- text / PDF path

_DATE_PATTERN = r"\d{2}/\d{2}/\d{4}|\d{2}-\d{2}-\d{4}|\d{4}-\d{2}-\d{2}"
_DATE_RE = re.compile(rf"(?<!\d)(?:{_DATE_PATTERN})(?!\d)")
_MONEY = r"(?:₹|Rs\.?|INR)?\s?[\d,]+(?:\.\d{1,2})?"
# A code is an upper-case token holding a digit or hyphen (INV01, PKG-CHOLE), so a
# description word such as CHEST is never read as a code.
_ROW_RE = re.compile(
    r"^\s*(?P<no>\d+)[.)]?\s+(?P<desc>.+?)\s+"
    r"(?:(?P<code>(?=[A-Z0-9-]*[\d-])[A-Z][A-Z0-9-]{2,})\s+)?"
    rf"(?P<qty>\d+)\s+(?P<rate>{_MONEY})\s+(?P<amount>{_MONEY})\s+(?P<date>{_DATE_PATTERN})\s*$"
)
_LABELS = {
    "patient name": "patient_name",
    "uhid": "uhid",
    "phone": "phone",
    "aadhaar": "aadhaar",
    "address": "address",
    "dob": "date_of_birth",
    "date of birth": "date_of_birth",
    "scheme": "scheme",
    "admission date": "admission_date",
    "discharge date": "discharge_date",
    "package code": "package_code",
    "grand total": "grand_total",
}
_LABEL_RE = re.compile(
    rf"^\s*({'|'.join(re.escape(k) for k in _LABELS)})\s*:\s*(.*?)\s*$", re.IGNORECASE
)
_COLUMN_HEADER_RE = re.compile(r"^\s*(s\.?\s*no|no\.?|#)\b.*\bqty\b", re.IGNORECASE)
_DAY_RE = re.compile(r"^day\s+(-?\d+)$", re.IGNORECASE)


def _parse_date(text: str) -> date:
    for fmt in ("%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(text.strip(), fmt).date()
        except ValueError:
            continue
    raise ExtractionError("invalid_date")


def _parse_header(labels: dict[str, str]) -> tuple[BillHeader, IdentityFields]:
    try:
        scheme = labels["scheme"].upper()
        if scheme not in SCHEMES:
            raise ExtractionError("missing_header_field")
        header = BillHeader(
            scheme=scheme,
            admission_date=_parse_date(labels["admission_date"]),
            discharge_date=_parse_date(labels["discharge_date"]),
            bill_total_paise=rupees_to_paise(labels["grand_total"]),
            package_code=labels.get("package_code") or None,
        )
    except KeyError:
        raise ExtractionError("missing_header_field") from None
    dob = labels.get("date_of_birth")
    identity = IdentityFields(
        patient_name=labels.get("patient_name") or None,
        uhid=labels.get("uhid") or None,
        phone=labels.get("phone") or None,
        aadhaar=labels.get("aadhaar") or None,
        address=labels.get("address") or None,
        date_of_birth=_parse_date(dob) if dob else None,
    )
    return header, identity


def extract_pdf(data: bytes, provider: Optional[Provider] = None) -> ExtractedBill:
    """Text-based PDF via pypdf, then extract_text. (FR-02)"""
    try:
        reader = PdfReader(io.BytesIO(data))
        text = "\n".join(page.extract_text() or "" for page in reader.pages)
    except Exception:  # untrusted bytes: any parser failure is bad input, never a 500
        raise ExtractionError("invalid_pdf") from None
    bill = extract_text(text, provider)
    return bill if bill.method == "llm_fallback" else ExtractedBill(
        bill.header, bill.lines, bill.identity, "pdf"
    )


def extract_text(text: str, provider: Optional[Provider] = None) -> ExtractedBill:
    """Deterministic header labels + line-table regex; LLM fallback only when no row
    matches. (FR-02)"""
    labels: dict[str, str] = {}
    body: list[str] = []
    lines: list[ExtractedLine] = []
    section: Optional[str] = None
    for raw in text.splitlines():
        if not raw.strip():
            continue
        label = _LABEL_RE.match(raw)
        if label:
            labels[_LABELS[label.group(1).lower()]] = label.group(2)
            continue
        body.append(raw)
        row = _ROW_RE.match(raw)
        if row:
            code = row.group("code")
            lines.append(
                ExtractedLine(
                    line_no=int(row.group("no")),
                    description=row.group("desc").strip(),
                    code=code,
                    quantity=int(row.group("qty")),
                    rate_paise=rupees_to_paise(row.group("rate")),
                    amount_paise=rupees_to_paise(row.group("amount")),
                    service_date=_parse_date(row.group("date")),
                    category=categorise(section, code),
                )
            )
        elif not _COLUMN_HEADER_RE.match(raw):
            section = raw.strip()

    header, identity = _parse_header(labels)
    if lines:
        return ExtractedBill(header, lines, identity, "pdf")
    return _llm_fallback(header, identity, body, provider)


# ---------------------------------------------------------------- LLM fallback


class _LlmLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    line_no: StrictStr
    description: StrictStr
    code: Optional[StrictStr] = None
    quantity: StrictStr
    rate: StrictStr
    amount: StrictStr
    service_day: StrictStr
    section: Optional[StrictStr] = None


class _LlmLines(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lines: list[_LlmLine]


FALLBACK_SYSTEM = (
    "Extract the itemised hospital bill lines from the bill text. Return only JSON of the "
    'form {"lines": [{"line_no", "description", "code", "quantity", "rate", "amount", '
    '"service_day", "section"}]}. Every value is a string copied exactly as printed '
    '(code and section may be null); service_day is the "day N" text. Never compute, '
    "convert or invent any number."
)


def _to_day_offsets(text: str, admission: date) -> str:
    """Exact dates become day offsets before anything reaches the LLM. (SEC-02)"""
    return _DATE_RE.sub(lambda m: f"day {(_parse_date(m.group(0)) - admission).days + 1}", text)


def _llm_fallback(
    header: BillHeader, identity: IdentityFields, body: list[str], provider: Optional[Provider]
) -> ExtractedBill:
    """Messy-column fallback: the model returns strings; this code converts them. (FR-02, AI-05)"""
    masked = _to_day_offsets("\n".join(body), header.admission_date)
    result = call_llm(
        system=FALLBACK_SYSTEM,
        user_parts={"bill_data": masked},
        identity=identity,
        schema_model=_LlmLines,
        provider=provider,
    )
    lines = []
    try:
        for item in result.lines:
            day = _DAY_RE.match(item.service_day.strip())
            quantity = item.quantity.strip()
            if not day or not quantity.isdigit() or int(quantity) <= 0:
                raise ExtractionError("fallback_invalid_line")
            code = (item.code or "").strip() or None
            lines.append(
                ExtractedLine(
                    line_no=int(item.line_no.strip()),
                    description=item.description.strip(),
                    code=code,
                    quantity=int(quantity),
                    rate_paise=rupees_to_paise(item.rate),
                    amount_paise=rupees_to_paise(item.amount),
                    service_date=header.admission_date + timedelta(days=int(day.group(1)) - 1),
                    category=categorise(item.section, code),
                )
            )
    except (ExtractionError, ValueError):
        raise ExtractionError("fallback_invalid_line") from None
    if not lines:
        raise ExtractionError("fallback_invalid_line")
    return ExtractedBill(header, lines, identity, "llm_fallback")
