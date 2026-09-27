"""SQLAlchemy 2 models for every table in SPEC §5. (FR-27, NFR-03)

Layering (NFR-07): this module imports only app.db, never rules/rag/masking/llm/agent/routes.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import List, Optional

from sqlalchemy import Boolean, CheckConstraint, Date, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base, UTCDateTime, utc_now

SCHEMES = ("PMJAY", "CGHS", "PRIVATE")

CASE_STATUSES = (
    "uploaded",
    "extraction_mismatch",
    "extracted",
    "analysed",
    "analysis_partial",
    "in_review",
    "approved",
    "closed_no_findings",
    "letter_ready",
)

CATEGORIES = (
    "room",
    "doctor_fee",
    "nursing",
    "ot",
    "investigation",
    "medicine",
    "implant",
    "consumable",
    "other",
)

FINDING_TYPES = (
    "rate_above_schedule",
    "package_overcharge",
    "package_inclusion_billed_separately",
    "package_match_needs_review",
    "room_rent_cap_breach",
    "estimated_proportionate_deduction",
    "possible_duplicate",
    "possible_non_payable",
    "request_itemisation",
    "not_checked",
    "suspicious_instruction_in_document",
)

CONFIDENCE_LEVELS = ("sure", "needs_review")

FINDING_STATUSES = ("proposed", "approved", "rejected", "superseded")

ENTITY_TYPES = (
    "case", "bill_line", "finding", "review", "letter", "rate_table", "policy",
    "reviewer", "session",
)

REVIEW_ACTIONS = ("approve", "reject")

REVIEWER_ROLES = ("uploader", "reviewer", "admin")


def _in_list(column: str, values: tuple) -> str:
    joined = ", ".join(f"'{v}'" for v in values)
    return f"{column} IN ({joined})"


def _money_check(column: str, nullable: bool = False) -> str:
    rule = f"{column} >= 0 AND typeof({column}) = 'integer'"
    return f"{column} IS NULL OR ({rule})" if nullable else rule


class Case(Base):
    """`cases` table (SPEC §5)."""

    __tablename__ = "cases"
    __table_args__ = (
        CheckConstraint(_in_list("scheme", SCHEMES), name="ck_cases_scheme"),
        CheckConstraint(_money_check("bill_total_paise"), name="ck_cases_bill_total_paise"),
        CheckConstraint(_in_list("status", CASE_STATUSES), name="ck_cases_status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    patient_ref: Mapped[str] = mapped_column(String, nullable=False)
    scheme: Mapped[str] = mapped_column(String, nullable=False)
    policy_id: Mapped[int] = mapped_column(ForeignKey("policies.id"), nullable=False)
    package_code: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    admission_date: Mapped[date] = mapped_column(Date, nullable=False)
    discharge_date: Mapped[date] = mapped_column(Date, nullable=False)
    bill_total_paise: Mapped[int] = mapped_column(Integer, nullable=False)
    analysis_run: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    status: Mapped[str] = mapped_column(String, nullable=False, default="uploaded")
    uploaded_by: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime, nullable=False, default=utc_now, onupdate=utc_now
    )

    policy: Mapped["Policy"] = relationship("Policy")
    case_identity: Mapped[Optional["CaseIdentity"]] = relationship(
        "CaseIdentity", back_populates="case", uselist=False
    )
    bill_lines: Mapped[List["BillLine"]] = relationship("BillLine", back_populates="case")
    findings: Mapped[List["Finding"]] = relationship("Finding", back_populates="case")


class CaseIdentity(Base):
    """`case_identity` table. Read only by masking pass 1 and letter rendering (SEC-02, SEC-09, SEC-11)."""

    __tablename__ = "case_identity"

    case_id: Mapped[int] = mapped_column(ForeignKey("cases.id"), primary_key=True)
    patient_name: Mapped[str] = mapped_column(String, nullable=False)
    uhid: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    phone: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    aadhaar: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    address: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    date_of_birth: Mapped[Optional[date]] = mapped_column(Date, nullable=True)

    case: Mapped["Case"] = relationship("Case", back_populates="case_identity")


class BillLine(Base):
    """`bill_lines` table."""

    __tablename__ = "bill_lines"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_bill_lines_quantity"),
        CheckConstraint(_money_check("rate_paise"), name="ck_bill_lines_rate_paise"),
        CheckConstraint(_money_check("amount_paise"), name="ck_bill_lines_amount_paise"),
        CheckConstraint(
            f"category IS NULL OR ({_in_list('category', CATEGORIES)})",
            name="ck_bill_lines_category",
        ),
        UniqueConstraint("case_id", "line_no", name="uq_bill_lines_case_line"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("cases.id"), nullable=False)
    line_no: Mapped[int] = mapped_column(Integer, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    code: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    rate_paise: Mapped[int] = mapped_column(Integer, nullable=False)
    amount_paise: Mapped[int] = mapped_column(Integer, nullable=False)
    service_date: Mapped[date] = mapped_column(Date, nullable=False)
    category: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    corrected: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    corrected_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)

    case: Mapped["Case"] = relationship("Case", back_populates="bill_lines")


class RateTable(Base):
    """`rate_tables` table."""

    __tablename__ = "rate_tables"
    __table_args__ = (CheckConstraint(_in_list("scheme", SCHEMES), name="ck_rate_tables_scheme"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    scheme: Mapped[str] = mapped_column(String, nullable=False)
    name: Mapped[str] = mapped_column(String, nullable=False)
    version: Mapped[str] = mapped_column(String, nullable=False)
    effective_from: Mapped[date] = mapped_column(Date, nullable=False)
    effective_to: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    source_file: Mapped[str] = mapped_column(String, nullable=False)

    rate_entries: Mapped[List["RateEntry"]] = relationship("RateEntry", back_populates="rate_table")


class RateEntry(Base):
    """`rate_entries` table."""

    __tablename__ = "rate_entries"
    __table_args__ = (
        CheckConstraint(_money_check("amount_paise"), name="ck_rate_entries_amount_paise"),
        UniqueConstraint(
            "rate_table_id", "code", "effective_from", name="uq_rate_entries_table_code_from"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    rate_table_id: Mapped[int] = mapped_column(ForeignKey("rate_tables.id"), nullable=False)
    code: Mapped[str] = mapped_column(String, nullable=False)
    name: Mapped[str] = mapped_column(String, nullable=False)
    amount_paise: Mapped[int] = mapped_column(Integer, nullable=False)
    inclusions: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    effective_from: Mapped[date] = mapped_column(Date, nullable=False)
    effective_to: Mapped[Optional[date]] = mapped_column(Date, nullable=True)

    rate_table: Mapped["RateTable"] = relationship("RateTable", back_populates="rate_entries")


class Policy(Base):
    """`policies` table."""

    __tablename__ = "policies"
    __table_args__ = (CheckConstraint(_in_list("scheme", SCHEMES), name="ck_policies_scheme"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    scheme: Mapped[str] = mapped_column(String, nullable=False)
    title: Mapped[str] = mapped_column(String, nullable=False)
    version: Mapped[str] = mapped_column(String, nullable=False)
    effective_from: Mapped[date] = mapped_column(Date, nullable=False)
    effective_to: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    source_file: Mapped[str] = mapped_column(String, nullable=False)

    policy_chunks: Mapped[List["PolicyChunk"]] = relationship("PolicyChunk", back_populates="policy")
    policy_limits: Mapped[Optional["PolicyLimits"]] = relationship(
        "PolicyLimits", back_populates="policy", uselist=False
    )


class PolicyChunk(Base):
    """`policy_chunks` table. Verbatim text for BM25 and citation display (FR-06, FR-27)."""

    __tablename__ = "policy_chunks"
    __table_args__ = (
        UniqueConstraint("policy_id", "chunk_index", name="uq_policy_chunks_policy_index"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    policy_id: Mapped[int] = mapped_column(ForeignKey("policies.id"), nullable=False)
    section: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)

    policy: Mapped["Policy"] = relationship("Policy", back_populates="policy_chunks")


class PolicyLimits(Base):
    """`policy_limits` table. Used by FR-11 (room-rent cap) and FR-12 (proportionate deduction)."""

    __tablename__ = "policy_limits"
    __table_args__ = (
        CheckConstraint(_money_check("sum_insured_paise"), name="ck_policy_limits_sum_insured"),
        CheckConstraint(
            _money_check("room_rent_cap_per_day_paise", nullable=True),
            name="ck_policy_limits_room_rent_cap_per_day",
        ),
        CheckConstraint(
            "room_rent_cap_percent_of_si IS NULL OR room_rent_cap_percent_of_si >= 0",
            name="ck_policy_limits_room_rent_cap_percent",
        ),
        CheckConstraint(
            "(room_rent_cap_per_day_paise IS NULL) != (room_rent_cap_percent_of_si IS NULL)",
            name="ck_policy_limits_exactly_one_cap_form",
        ),
        CheckConstraint(
            "copay_percent >= 0 AND copay_percent <= 100",
            name="ck_policy_limits_copay_percent",
        ),
    )

    policy_id: Mapped[int] = mapped_column(ForeignKey("policies.id"), primary_key=True)
    sum_insured_paise: Mapped[int] = mapped_column(Integer, nullable=False)
    room_rent_cap_per_day_paise: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    room_rent_cap_percent_of_si: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    copay_percent: Mapped[int] = mapped_column(Integer, nullable=False)
    sublimits: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    supports_proportionate_deduction: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )

    policy: Mapped["Policy"] = relationship("Policy", back_populates="policy_limits")


class Finding(Base):
    """`findings` table. Amounts and confidence are set only by rules.py (AI-04, AI-05, FR-27)."""

    __tablename__ = "findings"
    __table_args__ = (
        CheckConstraint(_in_list("type", FINDING_TYPES), name="ck_findings_type"),
        CheckConstraint(_in_list("confidence", CONFIDENCE_LEVELS), name="ck_findings_confidence"),
        CheckConstraint(_money_check("amount_paise", nullable=True), name="ck_findings_amount_paise"),
        CheckConstraint(_in_list("status", FINDING_STATUSES), name="ck_findings_status"),
        CheckConstraint(
            "bill_line_id IS NOT NULL OR rate_entry_id IS NOT NULL",
            name="ck_findings_bill_line_or_rate_entry",
        ),
        UniqueConstraint(
            "case_id", "analysis_run", "bill_line_id", "type", name="uq_findings_case_run_line_type"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("cases.id"), nullable=False)
    analysis_run: Mapped[int] = mapped_column(Integer, nullable=False)
    bill_line_id: Mapped[Optional[int]] = mapped_column(ForeignKey("bill_lines.id"), nullable=True)
    rate_entry_id: Mapped[Optional[int]] = mapped_column(ForeignKey("rate_entries.id"), nullable=True)
    type: Mapped[str] = mapped_column(String, nullable=False)
    confidence: Mapped[str] = mapped_column(String, nullable=False)
    amount_paise: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    excluded_from_total: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    citation_document: Mapped[str] = mapped_column(String, nullable=False)
    citation_section: Mapped[str] = mapped_column(String, nullable=False)
    citation_version: Mapped[str] = mapped_column(String, nullable=False)
    citation_chunk: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    explanation: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String, nullable=False, default="proposed")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime, nullable=False, default=utc_now, onupdate=utc_now
    )

    case: Mapped["Case"] = relationship("Case", back_populates="findings")
    bill_line: Mapped[Optional["BillLine"]] = relationship("BillLine")
    rate_entry: Mapped[Optional["RateEntry"]] = relationship("RateEntry")


class Review(Base):
    """`reviews` table."""

    __tablename__ = "reviews"
    __table_args__ = (
        CheckConstraint(_in_list("action", REVIEW_ACTIONS), name="ck_reviews_action"),
        CheckConstraint(
            "action = 'approve' OR (action = 'reject' AND reason IS NOT NULL)",
            name="ck_reviews_reject_requires_reason",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    finding_id: Mapped[int] = mapped_column(ForeignKey("findings.id"), nullable=False)
    reviewer_id: Mapped[str] = mapped_column(String, nullable=False)
    action: Mapped[str] = mapped_column(String, nullable=False)
    reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    edited_explanation: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utc_now)

    finding: Mapped["Finding"] = relationship("Finding")


class Letter(Base):
    """`letters` table. Always `draft`; never sent by the system (FR-19, SEC-09)."""

    __tablename__ = "letters"
    __table_args__ = (CheckConstraint("status = 'draft'", name="ck_letters_status_draft_only"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("cases.id"), nullable=False)
    finding_ids: Mapped[str] = mapped_column(Text, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False, default="draft")
    generated_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utc_now)

    case: Mapped["Case"] = relationship("Case")


class AgentMemory(Base):
    """`agent_memory` table. Recalled by `scope` (finding_type:scheme) (FR-18)."""

    __tablename__ = "agent_memory"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    scope: Mapped[str] = mapped_column(String, nullable=False)
    finding_type: Mapped[str] = mapped_column(String, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    source_review_id: Mapped[int] = mapped_column(ForeignKey("reviews.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utc_now)

    source_review: Mapped["Review"] = relationship("Review")


class Reviewer(Base):
    """`reviewers` table. The PoC's actor identity (§2, FR-32); holds no PHI —
    `display_name` is a synthetic staff name, never a patient name. (SEC-20)"""

    __tablename__ = "reviewers"
    __table_args__ = (
        UniqueConstraint("username", name="uq_reviewers_username"),
        CheckConstraint(_in_list("role", REVIEWER_ROLES), name="ck_reviewers_role"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String, nullable=False)
    display_name: Mapped[str] = mapped_column(String, nullable=False)
    password_hash: Mapped[str] = mapped_column(String, nullable=False)
    role: Mapped[str] = mapped_column(String, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utc_now)


class Session(Base):
    """`sessions` table. Only `token_hash` is stored — the raw token is returned once,
    in the `Set-Cookie` response, and never persisted (SEC-16)."""

    __tablename__ = "sessions"
    __table_args__ = (UniqueConstraint("token_hash", name="uq_sessions_token_hash"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    token_hash: Mapped[str] = mapped_column(String, nullable=False)
    reviewer_id: Mapped[int] = mapped_column(ForeignKey("reviewers.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utc_now)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)

    reviewer: Mapped["Reviewer"] = relationship("Reviewer")


class LoginAttempt(Base):
    """`login_attempts` table. `username_hmac` only — never the plaintext username or
    password (SEC-19)."""

    __tablename__ = "login_attempts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username_hmac: Mapped[str] = mapped_column(String, nullable=False)
    succeeded: Mapped[bool] = mapped_column(Boolean, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utc_now)


class AuditEvent(Base):
    """`audit_events` table. Append-only: no update/delete path exists anywhere in the app (FR-28)."""

    __tablename__ = "audit_events"
    __table_args__ = (
        CheckConstraint(_in_list("entity_type", ENTITY_TYPES), name="ck_audit_events_entity_type"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    entity_type: Mapped[str] = mapped_column(String, nullable=False)
    entity_id: Mapped[int] = mapped_column(Integer, nullable=False)
    actor_id: Mapped[str] = mapped_column(String, nullable=False)
    action: Mapped[str] = mapped_column(String, nullable=False)
    old_value: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    new_value: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utc_now)
