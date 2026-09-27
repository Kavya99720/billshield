"""pydantic v2 request/response models for the HTTP API. (SPEC §12)

No response model ever carries a case_identity field (FR-24, POLICY §1) — GET
/cases/{id}/letter is the sole exception, and even there the real values are filled in by
app/services.py from app/letters.py, never read here. Money fields are `int` paise, never
`float` (POLICY §2). ReviewRequest has no amount field, and `extra="forbid"` rejects one
if sent anyway (FR-17).

Layering (NFR-07): imports only stdlib, pydantic and json; never app.models, app.db or
any other app/ module, so these models carry no ORM behaviour of their own.
"""
from __future__ import annotations

import json
from datetime import date, datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator, model_validator


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _OrmBase(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# ---------------------------------------------------------------- requests


class CaseUpload(_Base):
    """POST /cases. Exactly one of `bill` (a structured JSON bill, shaped like
    samples/bills/clean_bill.json) or `pdf_base64` (a base64-encoded text PDF) must be
    given (FR-01, FR-02)."""

    policy_id: StrictInt
    bill: Optional[dict] = None
    pdf_base64: Optional[str] = None

    @model_validator(mode="after")
    def _exactly_one_source(self) -> "CaseUpload":
        if (self.bill is None) == (self.pdf_base64 is None):
            raise ValueError("exactly one of bill or pdf_base64 is required")
        return self


class LineCorrection(_Base):
    """POST /cases/{id}/lines/{line_id}/correct. (FR-04)"""

    amount_paise: Optional[StrictInt] = None
    quantity: Optional[StrictInt] = None
    rate_paise: Optional[StrictInt] = None
    reason: str


class ReviewRequest(_Base):
    """POST /findings/{id}/review. No amount field — reviewers may only approve, reject
    or edit the explanation text (FR-17)."""

    action: Literal["approve", "reject"]
    reason: Optional[str] = None
    edited_explanation: Optional[str] = None


class LoginRequest(_Base):
    """POST /auth/login. (FR-32)"""

    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=1024)


class RateTableUpload(_Base):
    """POST /admin/rate-tables. (FR-26)"""

    csv_text: str
    scheme: str
    source_file: str
    effective_from: date
    effective_to: Optional[date] = None


class PolicyUpload(_Base):
    """POST /admin/policies. `limits` is the optional policy_limits payload (FR-26)."""

    text: str
    scheme: str
    source_file: str
    effective_from: date
    effective_to: Optional[date] = None
    limits: Optional[dict] = None


# ---------------------------------------------------------------- responses


def _parse_json_field(value: object) -> object:
    if value is None or not isinstance(value, str):
        return value
    return json.loads(value)


class CaseOut(_OrmBase):
    """The `cases` columns only — never a case_identity field (FR-24)."""

    id: int
    patient_ref: str
    scheme: str
    policy_id: int
    package_code: Optional[str]
    admission_date: date
    discharge_date: date
    bill_total_paise: int
    analysis_run: int
    status: str
    uploaded_by: str
    created_at: datetime
    updated_at: datetime


class BillLineOut(_OrmBase):
    id: int
    case_id: int
    line_no: int
    description: str
    code: Optional[str]
    quantity: int
    rate_paise: int
    amount_paise: int
    service_date: date
    category: Optional[str]
    corrected: bool
    corrected_at: Optional[datetime]


class FindingOut(_OrmBase):
    id: int
    case_id: int
    analysis_run: int
    bill_line_id: Optional[int]
    rate_entry_id: Optional[int]
    type: str
    confidence: str
    amount_paise: Optional[int]
    excluded_from_total: bool
    citation_document: str
    citation_section: str
    citation_version: str
    citation_chunk: Optional[str]
    explanation: Optional[str]
    status: str
    created_at: datetime
    updated_at: datetime


class ReviewOut(_OrmBase):
    id: int
    finding_id: int
    reviewer_id: str
    action: str
    reason: Optional[str]
    edited_explanation: Optional[str]
    created_at: datetime


class AuditEventOut(_OrmBase):
    id: int
    entity_type: str
    entity_id: int
    actor_id: str
    action: str
    old_value: Optional[dict] = None
    new_value: Optional[dict] = None
    created_at: datetime

    @field_validator("old_value", "new_value", mode="before")
    @classmethod
    def _parse(cls, value: object) -> object:
        return _parse_json_field(value)


class RateTableOut(_OrmBase):
    id: int
    scheme: str
    name: str
    version: str
    effective_from: date
    effective_to: Optional[date]
    source_file: str


class PolicyOut(_OrmBase):
    id: int
    scheme: str
    title: str
    version: str
    effective_from: date
    effective_to: Optional[date]
    source_file: str


class LetterOut(_OrmBase):
    id: int
    case_id: int
    finding_ids: list[int] = Field(default_factory=list)
    content: str
    status: str
    generated_at: datetime

    @field_validator("finding_ids", mode="before")
    @classmethod
    def _parse(cls, value: object) -> object:
        return _parse_json_field(value)


class TotalsOut(_Base):
    """rules.compute_totals, current analysis_run only; zeroed before any findings exist
    (FR-16, FR-31)."""

    headline_paise: int
    possibly_also_paise: int
    proportionate_deduction_paise: int
    itemisation_paise: int
    not_checked_paise: int
    not_checked_count: int


class CaseDetailOut(_Base):
    """GET /cases/{id}, POST /cases/{id}/analyse. (§12, FR-31)"""

    case: CaseOut
    bill_lines: list[BillLineOut]
    findings: list[FindingOut]
    totals: TotalsOut
    gate_reasons: list[str] = Field(default_factory=list)


class CorrectionOut(_Base):
    """POST /cases/{id}/lines/{line_id}/correct. (§12, FR-04)"""

    bill_line: BillLineOut
    audit_event: AuditEventOut
    gate_passed: bool
    gate_reasons: list[str]


class ReviewResultOut(_Base):
    """POST /findings/{id}/review. (§12, FR-17)"""

    finding: FindingOut
    review: ReviewOut


class RateTableLoadOut(_Base):
    """POST /admin/rate-tables. (§12, FR-26)"""

    rate_table: RateTableOut
    entry_count: int


class PolicyLoadOut(_Base):
    """POST /admin/policies. (§12, FR-26)"""

    policy: PolicyOut
    chunk_count: int


class HealthOut(_Base):
    """GET /health. (FR-21)"""

    status: Literal["ok"] = "ok"


class MeOut(_Base):
    """POST /auth/login, GET /auth/me. `csrf_token` must be echoed back as
    `X-CSRF-Token` on every session-authenticated state change (FR-32, FR-34, SEC-17)."""

    username: str
    display_name: str
    role: str
    csrf_token: str
    expires_at: datetime
