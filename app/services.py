"""Case and finding state machines, the single transition guard, the audit writer, and
every write path routes will call: upload, line correction, analyse/retry, review with
the four-eyes rule, letter generation, the review queue, and the admin loaders.
(FR-01, FR-04, FR-17, FR-18, FR-19, FR-20, FR-26, FR-27, FR-28, FR-29, §2, AI-02, AI-06)

Layering (NFR-07): imports app.extract (types only), app.rules, app.rag, app.agent,
app.letters, app.masking, app.models and app.db.utc_now. Never imports app.routes or
app.llm directly, and never names CaseIdentity — the only case_identity reads/writes go
through masking.load_identity/store_identity (SEC-11).

Every domain error below carries only status/id/error-code information, never bill text,
explanations or identity (SEC-07, POLICY §5).
"""
from __future__ import annotations

import base64
import binascii
import csv
import io
import json
import logging
import uuid
from pathlib import Path
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import extract, letters, rules
from app.agent import AgentError, run_agent
from app.db import utc_now
from app.extract import ExtractedBill, ExtractionError
from app.llm import Provider
from app.masking import load_identity, mask_text, store_identity
from app.models import (
    SCHEMES,
    AgentMemory,
    AuditEvent,
    BillLine,
    Case,
    Finding,
    Letter,
    Policy,
    PolicyChunk,
    PolicyLimits,
    RateEntry,
    RateTable,
    Review,
    Reviewer,
)
from app.rag import chunk_policy

logger = logging.getLogger(__name__)

REVIEWABLE_CASE_STATUSES = ("analysed", "analysis_partial", "in_review")

# Case state machine, copied edge-for-edge from SPEC §4 / ARCHITECTURE §4. Every
# transition not listed here is invalid and rejected with Conflict (FR-29).
CASE_TRANSITIONS: dict[str, set[str]] = {
    "uploaded": {"extraction_mismatch", "extracted"},
    "extraction_mismatch": {"extraction_mismatch", "extracted"},
    "extracted": {"analysed", "analysis_partial", "uploaded"},
    "analysed": {"in_review", "uploaded"},
    "analysis_partial": {"analysed", "analysis_partial", "in_review", "uploaded"},
    "in_review": {"approved", "closed_no_findings", "uploaded"},
    "approved": {"letter_ready"},
    "closed_no_findings": set(),
    "letter_ready": set(),
}

# Finding state machine, copied edge-for-edge from SPEC §4. (FR-29)
FINDING_TRANSITIONS: dict[str, set[str]] = {
    "proposed": {"approved", "rejected", "superseded"},
    "approved": set(),
    "rejected": set(),
    "superseded": set(),
}

_LIMITS_KEYS = frozenset(
    {
        "sum_insured_paise",
        "room_rent_cap_per_day_paise",
        "room_rent_cap_percent_of_si",
        "copay_percent",
        "sublimits",
        "supports_proportionate_deduction",
    }
)


class NotFound(Exception):
    """Requested case/finding/line does not exist."""


class Forbidden(Exception):
    """Four-eyes violation: the uploader may never review their own case's findings. (§2, FR-17)"""


class Conflict(Exception):
    """An invalid state transition, or an action not allowed in the case's current state. (FR-29)"""


class BadRequest(Exception):
    """Malformed input: bad correction fields, bad admin-load data, missing reason, etc."""


class Unavailable(Exception):
    """The agent run failed; the case has moved to analysis_partial. (AI-02, AI-06)"""

    def __init__(self, case_id: int, error_code: str) -> None:
        super().__init__(error_code)
        self.case_id = case_id
        self.error_code = error_code


# ---------------------------------------------------------------- audit + transition guard


def write_audit(
    db: Session,
    entity_type: str,
    entity_id: int,
    action: str,
    actor_id: str,
    old_value: Optional[dict] = None,
    new_value: Optional[dict] = None,
) -> AuditEvent:
    """Append-only audit event. `old_value`/`new_value` must hold only statuses, ids,
    counts and error codes — never bill text, explanations or identity (FR-28, SEC-07)."""
    event = AuditEvent(
        entity_type=entity_type,
        entity_id=entity_id,
        actor_id=actor_id,
        action=action,
        old_value=json.dumps(old_value, sort_keys=True) if old_value is not None else None,
        new_value=json.dumps(new_value, sort_keys=True) if new_value is not None else None,
    )
    db.add(event)
    db.flush()
    return event


def set_case_status(
    db: Session, case: Case, new_status: str, actor_id: str, extra_new: Optional[dict] = None
) -> None:
    """Guard and apply a case transition against CASE_TRANSITIONS; audits it. (FR-28, FR-29)"""
    if new_status not in CASE_TRANSITIONS.get(case.status, set()):
        raise Conflict(f"invalid case transition: {case.status} -> {new_status}")
    old_status = case.status
    case.status = new_status
    db.flush()
    write_audit(
        db, "case", case.id, "status_change", actor_id,
        {"status": old_status}, {"status": new_status, **(extra_new or {})},
    )


def set_finding_status(db: Session, finding: Finding, new_status: str, actor_id: str) -> None:
    """Guard and apply a finding transition against FINDING_TRANSITIONS; audits it. (FR-28, FR-29)"""
    if new_status not in FINDING_TRANSITIONS.get(finding.status, set()):
        raise Conflict(f"invalid finding transition: {finding.status} -> {new_status}")
    old_status = finding.status
    finding.status = new_status
    db.flush()
    write_audit(
        db, "finding", finding.id, "status_change", actor_id,
        {"status": old_status}, {"status": new_status},
    )


def _get_case(db: Session, case_id: int) -> Case:
    case = db.get(Case, case_id)
    if case is None:
        raise NotFound(f"case {case_id} not found")
    return case


def _get_finding(db: Session, finding_id: int) -> Finding:
    finding = db.get(Finding, finding_id)
    if finding is None:
        raise NotFound(f"finding {finding_id} not found")
    return finding


def _mask(db: Session, case_id: int, text: Optional[str]) -> Optional[str]:
    if text is None:
        return None
    return mask_text(text, load_identity(db, case_id))


def _run_gate(db: Session, case: Case, actor_id: str) -> rules.GateResult:
    """Run the FR-03 extraction gate and move the case accordingly. Creates no findings."""
    result = rules.extraction_gate(db, case.id)
    set_case_status(
        db, case, "extracted" if result.passed else "extraction_mismatch", actor_id,
        extra_new={"gate_passed": result.passed},
    )
    return result


# ---------------------------------------------------------------- FR-01 upload


def create_case(db: Session, bill: ExtractedBill, policy_id: int, actor_id: str) -> Case:
    """Store the case, its bill lines and identity, then run the extraction gate. (FR-01)"""
    policy = db.get(Policy, policy_id)
    if policy is None:
        raise BadRequest("policy not found")
    if policy.scheme != bill.header.scheme:
        raise BadRequest("bill scheme does not match policy scheme")
    if not bill.lines:
        raise BadRequest("bill has no lines")

    case = Case(
        patient_ref=f"SYN-{uuid.uuid4().hex[:8]}",
        scheme=bill.header.scheme,
        policy_id=policy.id,
        package_code=bill.header.package_code,
        admission_date=bill.header.admission_date,
        discharge_date=bill.header.discharge_date,
        bill_total_paise=bill.header.bill_total_paise,
        uploaded_by=actor_id,
    )
    db.add(case)
    db.flush()

    for extracted_line in bill.lines:
        db.add(
            BillLine(
                case_id=case.id,
                line_no=extracted_line.line_no,
                description=extracted_line.description,
                code=extracted_line.code,
                quantity=extracted_line.quantity,
                rate_paise=extracted_line.rate_paise,
                amount_paise=extracted_line.amount_paise,
                service_date=extracted_line.service_date,
                category=extracted_line.category,
            )
        )
    db.flush()

    store_identity(db, case.id, bill.identity)
    write_audit(
        db, "case", case.id, "create", actor_id, None,
        {"status": "uploaded", "scheme": case.scheme, "line_count": len(bill.lines)},
    )
    _run_gate(db, case, actor_id)

    db.commit()
    db.refresh(case)
    return case


def upload_case(
    db: Session,
    policy_id: int,
    actor_id: str,
    bill_json: Optional[dict] = None,
    pdf_base64: Optional[str] = None,
    provider: Optional[Provider] = None,
) -> Case:
    """HTTP-facing wrapper around create_case: decodes the upload (a structured JSON bill
    or a base64-encoded text PDF) and extracts it before storing the case. Exactly one of
    `bill_json`/`pdf_base64` is expected — the routes-layer schema already enforces that.
    (FR-01, FR-02)"""
    try:
        if pdf_base64 is not None:
            try:
                pdf_bytes = base64.b64decode(pdf_base64, validate=True)
            except (binascii.Error, ValueError):
                raise BadRequest("pdf_base64 is not valid base64") from None
            bill = extract.extract_pdf(pdf_bytes, provider=provider)
        else:
            bill = extract.extract_json(bill_json or {})
    except ExtractionError as exc:
        raise BadRequest(exc.error_code) from exc

    return create_case(db, bill, policy_id, actor_id)


# ---------------------------------------------------------------- FR-04 line correction


def correct_line(
    db: Session, case_id: int, line_id: int, changes: dict, reason: str, actor_id: str
) -> tuple[BillLine, rules.GateResult, AuditEvent]:
    """Correct a bill line, re-running the gate. Supersedes proposed findings and starts a
    new analysis_run when correcting after analysis, while no finding is approved. (FR-04)"""
    case = _get_case(db, case_id)
    line = next((l for l in case.bill_lines if l.id == line_id), None)
    if line is None:
        raise NotFound(f"line {line_id} not found on case {case_id}")

    if not reason or not reason.strip():
        raise BadRequest("a correction reason is required")

    allowed_fields = {"amount_paise", "quantity", "rate_paise"}
    if not changes or not set(changes) <= allowed_fields:
        raise BadRequest("changes may only set amount_paise, quantity and rate_paise")
    for field, value in changes.items():
        if isinstance(value, bool) or not isinstance(value, int):
            raise BadRequest(f"{field} must be an integer")
        if field == "quantity" and value <= 0:
            raise BadRequest("quantity must be > 0")
        if field != "quantity" and value < 0:
            raise BadRequest(f"{field} must be >= 0")

    status = case.status
    supersede = status in ("extracted", "analysed", "analysis_partial", "in_review")
    if supersede:
        if any(f.status == "approved" for f in rules.current_findings(db, case.id)):
            raise Conflict("cannot correct a line while an approved finding exists in this run")
    elif status != "extraction_mismatch":
        raise Conflict(f"cannot correct a line from status {status}")

    old_values = {field: getattr(line, field) for field in changes}
    for field, value in changes.items():
        setattr(line, field, value)
    line.corrected = True
    line.corrected_at = utc_now()
    db.flush()
    correction_audit = write_audit(
        db, "bill_line", line.id, "correct", actor_id, old_values,
        {**changes, "reason": _mask(db, case.id, reason)},
    )

    if supersede:
        for finding in rules.current_findings(db, case.id):
            if finding.status == "proposed":
                set_finding_status(db, finding, "superseded", actor_id)
        case.analysis_run += 1
        db.flush()
        set_case_status(db, case, "uploaded", actor_id)

    gate_result = _run_gate(db, case, actor_id)
    db.commit()
    db.refresh(line)
    db.refresh(correction_audit)
    return line, gate_result, correction_audit


# ---------------------------------------------------------------- AI-02/AI-06 analyse + retry


def analyse(db: Session, case_id: int, actor_id: str, provider: Optional[Provider] = None) -> Case:
    """Run rules.py (first run only) then the agent. On agent failure, roll back any
    partial agent work, move the case to analysis_partial and raise Unavailable. (AI-02, AI-06)"""
    case = _get_case(db, case_id)
    if case.status not in ("extracted", "analysis_partial"):
        raise Conflict(f"cannot analyse from status {case.status}")

    if case.status == "extracted":
        findings = rules.run_all_rules(db, case.id)
        for finding in findings:
            write_audit(
                db, "finding", finding.id, "create", actor_id, None,
                {
                    "type": finding.type,
                    "confidence": finding.confidence,
                    "amount_paise": finding.amount_paise,
                    "status": finding.status,
                },
            )
        db.commit()

    try:
        run_agent(db, case.id, provider=provider)
    except AgentError as exc:
        db.rollback()
        case = _get_case(db, case_id)
        set_case_status(db, case, "analysis_partial", actor_id, extra_new={"error_code": exc.error_code})
        db.commit()
        logger.warning("agent failure case_id=%s error_code=%s", case.id, exc.error_code)
        raise Unavailable(case.id, exc.error_code) from exc

    set_case_status(db, case, "analysed", actor_id)
    db.commit()
    db.refresh(case)
    return case


# ---------------------------------------------------------------- FR-17/FR-18 review


def review_finding(
    db: Session,
    finding_id: int,
    action: str,
    reason: Optional[str],
    edited_explanation: Optional[str],
    actor_id: str,
) -> tuple[Finding, Review]:
    """Approve or reject a finding, subject to the four-eyes rule. A reject writes its
    reason to agent_memory, masked. (FR-17, FR-18, §2, SEC-15)"""
    finding = _get_finding(db, finding_id)
    case = db.get(Case, finding.case_id)

    uploader = db.execute(select(Reviewer).where(Reviewer.username == case.uploaded_by)).scalar_one_or_none()
    if uploader is None:
        write_audit(db, "case", case.id, "four_eyes_denied", actor_id, None, {"finding_id": finding.id})
        db.commit()
        raise Forbidden("Four-eyes rule: uploader unknown")

    if actor_id == case.uploaded_by:
        write_audit(db, "case", case.id, "four_eyes_denied", actor_id, None, {"finding_id": finding.id})
        db.commit()
        raise Forbidden("Four-eyes rule: the case uploader cannot review its own findings")

    if action not in ("approve", "reject"):
        raise BadRequest("action must be approve or reject")
    if action == "reject" and not (reason and reason.strip()):
        raise BadRequest("a reject requires a reason")
    if case.status not in REVIEWABLE_CASE_STATUSES:
        raise Conflict(f"cannot review a finding while the case is {case.status}")
    if finding.analysis_run != case.analysis_run or finding.status != "proposed":
        raise Conflict("finding is not a proposed finding of the current analysis run")

    if case.status != "in_review":
        set_case_status(db, case, "in_review", actor_id)

    masked_reason = _mask(db, case.id, reason)
    masked_explanation = _mask(db, case.id, edited_explanation)
    if masked_explanation is not None:
        finding.explanation = masked_explanation
        db.flush()

    review = Review(
        finding_id=finding.id, reviewer_id=actor_id, action=action,
        reason=masked_reason, edited_explanation=masked_explanation,
    )
    db.add(review)
    db.flush()
    write_audit(db, "review", review.id, "create", actor_id, None, {"finding_id": finding.id, "action": action})

    set_finding_status(db, finding, "approved" if action == "approve" else "rejected", actor_id)

    if action == "reject":
        db.add(
            AgentMemory(
                scope=f"{finding.type}:{case.scheme}",
                finding_type=finding.type,
                reason=masked_reason,
                source_review_id=review.id,
            )
        )
        db.flush()

    current = rules.current_findings(db, case.id)
    if not any(f.status == "proposed" for f in current):
        final_status = "approved" if any(f.status == "approved" for f in current) else "closed_no_findings"
        set_case_status(db, case, final_status, actor_id)

    db.commit()
    db.refresh(finding)
    db.refresh(review)
    return finding, review


# ---------------------------------------------------------------- read helpers (§12)


def get_case_detail(
    db: Session, case_id: int,
) -> tuple[Case, list[BillLine], list[Finding], rules.Totals, list[str]]:
    """A case with its bill lines (line_no order), current-run findings only (§5),
    FR-16/FR-31 totals (rules.compute_totals; zeroed before any findings exist), and
    FR-03 gate_reasons: the current gate result's reasons, read-only and non-empty only
    while the case's current status is extraction_mismatch (FR-03, FR-31)."""
    case = _get_case(db, case_id)
    lines = sorted(case.bill_lines, key=lambda l: l.line_no)
    findings = rules.current_findings(db, case.id)
    totals = rules.compute_totals(db, case.id)
    gate_reasons = rules.extraction_gate(db, case.id).reasons if case.status == "extraction_mismatch" else []
    return case, lines, findings, totals, gate_reasons


def list_findings(db: Session, case_id: int) -> list[Finding]:
    """A case's findings, current analysis_run only (§5)."""
    _get_case(db, case_id)  # NotFound if the case doesn't exist
    return rules.current_findings(db, case_id)


def list_policies(db: Session) -> list[Policy]:
    """Policy metadata for the upload picker, ordered by id (FR-01)."""
    return list(db.scalars(select(Policy).order_by(Policy.id)))


def view_letter(db: Session, case_id: int) -> tuple[Letter, str]:
    """The case's letter with real identity details substituted for the view response
    only — never persisted, never sent to the LLM (SEC-09). This module still never
    names CaseIdentity; letters.render_for_view is the reader (SEC-11)."""
    _get_case(db, case_id)  # NotFound if the case doesn't exist
    stmt = select(Letter).where(Letter.case_id == case_id).order_by(Letter.id.desc())
    letter = db.scalars(stmt).first()
    if letter is None:
        raise NotFound(f"case {case_id} has no letter")
    return letter, letters.render_for_view(db, letter)


# ---------------------------------------------------------------- FR-19 letter


def generate_letter(db: Session, case_id: int, actor_id: str) -> Letter:
    """Draft the masked dispute letter from approved findings only. (FR-19)"""
    case = _get_case(db, case_id)
    if case.status != "approved":
        raise Conflict(f"cannot generate a letter from status {case.status}")

    try:
        content = letters.render_letter(db, case.id)
    except letters.NoApprovedFindings as exc:
        raise Conflict(str(exc)) from exc

    approved_ids = [f.id for f in rules.current_findings(db, case.id) if f.status == "approved"]
    letter = Letter(case_id=case.id, finding_ids=json.dumps(approved_ids), content=content)
    db.add(letter)
    db.flush()
    write_audit(db, "letter", letter.id, "create", actor_id, None, {"finding_count": len(approved_ids)})
    set_case_status(db, case, "letter_ready", actor_id)

    db.commit()
    db.refresh(letter)
    return letter


# ---------------------------------------------------------------- FR-20 review queue


def review_queue(db: Session) -> list[Case]:
    """Cases awaiting review: analysed/analysis_partial (awaiting first review) or in_review. (FR-20)"""
    stmt = select(Case).where(Case.status.in_(REVIEWABLE_CASE_STATUSES)).order_by(Case.id)
    return list(db.scalars(stmt))


# ---------------------------------------------------------------- FR-26 admin loaders


def load_rate_table_csv(
    db: Session,
    csv_text: str,
    scheme: str,
    effective_from,
    effective_to,
    source_file: str,
    actor_id: str,
) -> tuple[RateTable, int]:
    """Load a rate-table CSV (`code,name,amount_paise[,inclusions]`). Leading lines that
    start with `#` (the SYNTHETIC header every data file carries, POLICY §1) are skipped;
    data rows are never skipped. (FR-26)"""
    if scheme not in SCHEMES:
        raise BadRequest("unknown scheme")

    csv_lines = csv_text.splitlines(keepends=True)
    while csv_lines and csv_lines[0].lstrip().startswith("#"):
        csv_lines.pop(0)
    reader = csv.DictReader(io.StringIO("".join(csv_lines)))
    rows = list(reader)
    required_columns = {"code", "name", "amount_paise"}
    if reader.fieldnames is None or not required_columns <= set(reader.fieldnames):
        raise BadRequest("csv must have code, name and amount_paise columns")
    if not rows:
        raise BadRequest("csv has no rows")

    table = RateTable(
        scheme=scheme,
        name=Path(source_file).stem,
        version=effective_from.isoformat(),
        effective_from=effective_from,
        effective_to=effective_to,
        source_file=source_file,
    )
    db.add(table)
    db.flush()

    entries = []
    for row in rows:
        code = (row.get("code") or "").strip()
        name = (row.get("name") or "").strip()
        raw_amount = (row.get("amount_paise") or "").strip()
        if not code or not name or not raw_amount:
            raise BadRequest("csv row is missing a required field")
        try:
            amount_paise = int(raw_amount)
        except ValueError:
            raise BadRequest("amount_paise must be an integer") from None
        if amount_paise < 0:
            raise BadRequest("amount_paise must be >= 0")

        raw_inclusions = (row.get("inclusions") or "").strip()
        inclusions = [p.strip() for p in raw_inclusions.split("|") if p.strip()] or None
        entries.append(
            RateEntry(
                rate_table_id=table.id,
                code=code,
                name=name,
                amount_paise=amount_paise,
                inclusions=json.dumps(inclusions) if inclusions else None,
                effective_from=effective_from,
                effective_to=effective_to,
            )
        )
    db.add_all(entries)
    db.flush()

    write_audit(
        db, "rate_table", table.id, "load", actor_id, None,
        {"scheme": scheme, "name": table.name, "version": table.version, "entry_count": len(entries)},
    )
    db.commit()
    db.refresh(table)
    return table, len(entries)


def _validate_limits(limits: dict) -> dict:
    """Validate an optional FR-26 `limits` payload against §5 policy_limits: integer paise,
    exactly one cap form, a closed key set. Raises BadRequest on any violation."""
    if not isinstance(limits, dict) or not set(limits) <= _LIMITS_KEYS:
        raise BadRequest("limits: unknown key")

    def _int(key: str, *, required: bool, minimum: int, maximum: Optional[int] = None) -> Optional[int]:
        if key not in limits:
            if required:
                raise BadRequest(f"limits.{key} is required")
            return None
        value = limits[key]
        if isinstance(value, bool) or not isinstance(value, int):
            raise BadRequest(f"limits.{key} must be an integer")
        if value < minimum or (maximum is not None and value > maximum):
            raise BadRequest(f"limits.{key} is out of range")
        return value

    sum_insured_paise = _int("sum_insured_paise", required=True, minimum=0)
    per_day = _int("room_rent_cap_per_day_paise", required=False, minimum=0)
    percent = _int("room_rent_cap_percent_of_si", required=False, minimum=0, maximum=100)
    if (per_day is None) == (percent is None):
        raise BadRequest(
            "limits: exactly one of room_rent_cap_per_day_paise or room_rent_cap_percent_of_si"
        )
    copay_percent = _int("copay_percent", required=True, minimum=0, maximum=100)

    sublimits = limits.get("sublimits")
    sublimits_json = None
    if sublimits is not None:
        if not isinstance(sublimits, dict):
            raise BadRequest("limits.sublimits must be an object")
        for code, amount in sublimits.items():
            if not isinstance(code, str) or not code.strip():
                raise BadRequest("limits.sublimits keys must be non-empty strings")
            if isinstance(amount, bool) or not isinstance(amount, int) or amount < 0:
                raise BadRequest("limits.sublimits values must be integers >= 0")
        sublimits_json = json.dumps(sublimits) if sublimits else None

    supports = limits.get("supports_proportionate_deduction", False)
    if not isinstance(supports, bool):
        raise BadRequest("limits.supports_proportionate_deduction must be a bool")

    return {
        "sum_insured_paise": sum_insured_paise,
        "room_rent_cap_per_day_paise": per_day,
        "room_rent_cap_percent_of_si": percent,
        "copay_percent": copay_percent,
        "sublimits": sublimits_json,
        "supports_proportionate_deduction": supports,
    }


def load_policy_document(
    db: Session,
    text: str,
    scheme: str,
    effective_from,
    effective_to,
    source_file: str,
    actor_id: str,
    limits: Optional[dict] = None,
) -> tuple[Policy, int]:
    """Load a policy document (`.md`/`.txt`), chunked for BM25, with an optional `limits`
    object stored as `policy_limits`. (FR-26)"""
    if scheme not in SCHEMES:
        raise BadRequest("unknown scheme")
    if Path(source_file).suffix.lower() not in (".md", ".txt"):
        raise BadRequest("policy file must be .md or .txt")
    if not text or not text.strip():
        raise BadRequest("policy document is empty")

    title = None
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("# "):
            title = stripped[2:].strip()
            break
    title = title or Path(source_file).stem

    policy = Policy(
        scheme=scheme, title=title, version=effective_from.isoformat(),
        effective_from=effective_from, effective_to=effective_to, source_file=source_file,
    )
    db.add(policy)
    db.flush()

    chunks = chunk_policy(text)
    for section, index, chunk_text in chunks:
        db.add(PolicyChunk(policy_id=policy.id, section=section, chunk_index=index, text=chunk_text))
    db.flush()

    has_limits = limits is not None
    if has_limits:
        db.add(PolicyLimits(policy_id=policy.id, **_validate_limits(limits)))
        db.flush()

    write_audit(
        db, "policy", policy.id, "load", actor_id, None,
        {
            "scheme": scheme, "title": policy.title, "version": policy.version,
            "chunk_count": len(chunks), "has_limits": has_limits,
        },
    )
    db.commit()
    db.refresh(policy)
    return policy, len(chunks)
