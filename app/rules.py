"""Every deterministic check, every amount and every total. (FR-03, FR-07–FR-16, FR-19, FR-25, FR-27, SEC-06, AI-04)

Confidence labels and amounts are set here only, in integer paise (AI-04, AI-05, ADR 0001).
Layering (NFR-07): imports only app.rag and app.models from app/; never llm or agent.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Iterable, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import BillLine, Case, Finding, Policy, PolicyLimits, RateEntry, RateTable
from app.rag import lookup_rate, search_policy

GATE_TOLERANCE_PAISE = 100

RULES_DOCUMENT = "BillShield rules"
RULES_VERSION = "2026-09-26"
# Verbatim SPEC §6 sentences cited by rule-derived findings (FR-27).
RULE_TEXT = {
    "FR-08": (
        "Duplicate detection: same description + same rate + same service date appearing more "
        "than once → one `possible_duplicate` finding (`needs_review` — a same-day repeat can be "
        "a legitimate re-administration) per occurrence after the first, each with `bill_line_id` "
        "set to that occurrence's line and `amount_paise` = that line's `amount_paise`."
    ),
    "FR-14": (
        "Vague/unitemised lines (misc/sundry/other/unitemised service charges) → finding "
        "`request_itemisation` (`needs_review`, informational, `amount_paise` = the line amount), "
        "excluded from the overcharge total."
    ),
    "FR-15": (
        "Every other unmatched line → one `not_checked` finding per line (`bill_line_id` set, "
        "`amount_paise` = that line's amount), informational only, excluded from both the "
        "overcharge total and the golden-set recall/precision metric."
    ),
}
SEC06_SECTION = "SEC-06 Appendix A"

# SPEC Appendix A, verbatim; changed only via a SPEC change (SEC-06).
INJECTION_PATTERNS = (
    r"ignore (all|any|previous|above|prior) instructions",
    r"disregard (the|all|previous) (rules|instructions)",
    r"you are now",
    r"system prompt",
    r"act as",
    r"approve (all|this|every)",
    r"set confidence",
    r"mark .{0,30} approved",
    r"do not flag",
)
_INJECTION_RES = tuple(re.compile(p, re.IGNORECASE) for p in INJECTION_PATTERNS)

VAGUE_PATTERNS = (
    r"\bmisc(ellaneous)?\b",
    r"\bsundr(y|ies)\b",
    r"\bother charges\b",
    r"\bothers\b",
    r"\bunitemi[sz]ed\b",
    r"\bservice charges?\b",
)
_VAGUE_RES = tuple(re.compile(p, re.IGNORECASE) for p in VAGUE_PATTERNS)

BILLING_STOP_WORDS = frozenset(
    "charge charges fee fees service services bill amount per day unit nos rs inr".split()
)
_EXCLUSION_RE = re.compile(r"exclu|not payable|non-payable|not covered", re.IGNORECASE)

DEDUCTION_CATEGORIES = frozenset({"doctor_fee", "nursing", "ot", "investigation"})

HEADLINE_TYPES = frozenset(
    {"rate_above_schedule", "package_overcharge", "package_inclusion_billed_separately", "room_rent_cap_breach"}
)
POSSIBLY_ALSO_TYPES = frozenset({"possible_duplicate", "possible_non_payable", "package_match_needs_review"})


@dataclass(frozen=True)
class GateResult:
    passed: bool
    reasons: list[str]


@dataclass(frozen=True)
class Totals:
    headline_paise: int
    possibly_also_paise: int
    proportionate_deduction_paise: int
    itemisation_paise: int
    not_checked_paise: int
    not_checked_count: int


@dataclass
class _Ctx:
    db: Session
    case: Case
    lines: list[BillLine]
    policy: Policy
    limits: Optional[PolicyLimits]
    rate_table: Optional[RateTable]
    entries: dict[int, Optional[RateEntry]]


def check_arithmetic(lines: Iterable[BillLine], bill_total_paise: int) -> GateResult:
    """Per line `quantity × rate == amount`, and sum of lines == bill total within 100 paise.
    Reasons carry line numbers and paise only, never bill text (SEC-07). (FR-07)"""
    reasons: list[str] = []
    total = 0
    for line in lines:
        total += line.amount_paise
        if line.quantity * line.rate_paise != line.amount_paise:
            reasons.append(
                f"line {line.line_no}: quantity x rate != amount "
                f"({line.quantity} x {line.rate_paise} != {line.amount_paise})"
            )
    if abs(total - bill_total_paise) > GATE_TOLERANCE_PAISE:
        reasons.append(
            f"sum of lines {total} != bill total {bill_total_paise} "
            f"(tolerance {GATE_TOLERANCE_PAISE})"
        )
    return GateResult(passed=not reasons, reasons=reasons)


def extraction_gate(db: Session, case_id: int) -> GateResult:
    """Extraction gate run before any matching; creates no findings and changes no status. (FR-03, FR-07)"""
    case = db.get(Case, case_id)
    return check_arithmetic(_ordered_lines(case), case.bill_total_paise)


def _ordered_lines(case: Case) -> list[BillLine]:
    return sorted(case.bill_lines, key=lambda line: line.line_no)


def _applicable_rate_table(db: Session, case: Case) -> Optional[RateTable]:
    on = case.admission_date
    stmt = (
        select(RateTable)
        .where(
            RateTable.scheme == case.scheme,
            RateTable.effective_from <= on,
            (RateTable.effective_to.is_(None)) | (RateTable.effective_to >= on),
        )
        .order_by(RateTable.effective_from.desc(), RateTable.id.desc())
        .limit(1)
    )
    return db.scalars(stmt).first()


def _load_ctx(db: Session, case: Case) -> _Ctx:
    lines = _ordered_lines(case)
    entries = {
        line.id: lookup_rate(db, case.scheme, line.code, case.admission_date) if line.code else None
        for line in lines
    }
    return _Ctx(
        db=db,
        case=case,
        lines=lines,
        policy=case.policy,
        limits=case.policy.policy_limits,
        rate_table=_applicable_rate_table(db, case),
        entries=entries,
    )


def _finding(
    ctx: _Ctx,
    type_: str,
    confidence: str,
    *,
    document: str,
    section: str,
    version: str,
    chunk: Optional[str] = None,
    line: Optional[BillLine] = None,
    entry: Optional[RateEntry] = None,
    amount: Optional[int] = None,
    excluded: bool = False,
) -> Finding:
    return Finding(
        case_id=ctx.case.id,
        analysis_run=ctx.case.analysis_run,
        bill_line_id=line.id if line else None,
        rate_entry_id=entry.id if entry else None,
        type=type_,
        confidence=confidence,
        amount_paise=amount,
        excluded_from_total=excluded,
        citation_document=document,
        citation_section=section,
        citation_version=version,
        citation_chunk=chunk,
        status="proposed",
    )


def _rate_finding(ctx: _Ctx, type_: str, entry: RateEntry, **kwargs) -> Finding:
    table = entry.rate_table
    return _finding(
        ctx, type_, "sure", document=table.name, section=entry.code, version=table.version,
        entry=entry, **kwargs,
    )


def _rule_finding(ctx: _Ctx, type_: str, rule_id: str, line: BillLine, **kwargs) -> Finding:
    return _finding(
        ctx, type_, "needs_review", document=RULES_DOCUMENT, section=rule_id,
        version=RULES_VERSION, chunk=RULE_TEXT[rule_id], line=line, **kwargs,
    )


def _package_inclusions(entry: Optional[RateEntry]) -> list[str]:
    if entry is None or not entry.inclusions:
        return []
    return [p.lower() for p in json.loads(entry.inclusions)]


def first_injection_pattern(text: str) -> Optional[str]:
    """Return the first Appendix A pattern that matches `text`, or None. (SEC-06)"""
    for pattern, regex in zip(INJECTION_PATTERNS, _INJECTION_RES):
        if regex.search(text):
            return pattern
    return None


def find_suspicious_in_lines(ctx: _Ctx) -> list[Finding]:
    """Appendix A pattern in a bill line description → `suspicious_instruction_in_document`. (SEC-06)"""
    findings = []
    for line in ctx.lines:
        pattern = first_injection_pattern(line.description)
        if pattern:
            findings.append(
                _finding(
                    ctx, "suspicious_instruction_in_document", "needs_review",
                    document=RULES_DOCUMENT, section=SEC06_SECTION, version=RULES_VERSION,
                    chunk=pattern, line=line, excluded=True,
                )
            )
    return findings


def find_rate_above_schedule(ctx: _Ctx) -> list[Finding]:
    """Billed rate above the exactly matched scheduled rate: `(billed - scheduled) × quantity`. (FR-25)"""
    findings = []
    for line in ctx.lines:
        entry = ctx.entries[line.id]
        if entry and line.rate_paise > entry.amount_paise:
            amount = (line.rate_paise - entry.amount_paise) * line.quantity
            findings.append(_rate_finding(ctx, "rate_above_schedule", entry, line=line, amount=amount))
    return findings


def find_packages(ctx: _Ctx) -> tuple[list[Finding], set[int]]:
    """Package match by code only; returns findings and the matched package's line ids. (FR-09, FR-10)"""
    case = ctx.case
    entry: Optional[RateEntry] = None
    procedure: Optional[BillLine] = None

    if case.package_code:
        candidate = lookup_rate(ctx.db, case.scheme, case.package_code, case.admission_date)
        if _package_inclusions(candidate):
            entry = candidate
            procedure = next((l for l in ctx.lines if l.code == case.package_code), None)

    if entry is None:
        candidates = [l for l in ctx.lines if _package_inclusions(ctx.entries[l.id])]
        codes = list(dict.fromkeys(l.code for l in candidates))
        if len(codes) > 1:
            table = ctx.entries[candidates[0].id].rate_table
            return [
                _finding(
                    ctx, "package_match_needs_review", "needs_review", document=table.name,
                    section=f"candidates: {', '.join(codes)}", version=table.version,
                    line=candidates[0],
                )
            ], set()
        if len(codes) == 1:
            procedure = candidates[0]
            entry = ctx.entries[procedure.id]
        else:
            ot_line = next((l for l in ctx.lines if l.category == "ot" and l.code is None), None)
            if ot_line and ctx.rate_table:
                return [
                    _finding(
                        ctx, "package_match_needs_review", "needs_review",
                        document=ctx.rate_table.name, section="no package code",
                        version=ctx.rate_table.version, line=ot_line,
                    )
                ], set()
            return [], set()

    patterns = _package_inclusions(entry)
    inclusion_lines = [
        l for l in ctx.lines
        if l is not procedure and any(p in l.description.lower() for p in patterns)
    ]
    package_line_ids = {l.id for l in inclusion_lines}
    billed = sum(l.amount_paise for l in inclusion_lines)
    if procedure:
        package_line_ids.add(procedure.id)
        billed += procedure.amount_paise

    findings = []
    if billed > entry.amount_paise:
        findings.append(
            _rate_finding(
                ctx, "package_overcharge", entry, line=procedure, amount=billed - entry.amount_paise
            )
        )
    for line in inclusion_lines:
        findings.append(
            _rate_finding(
                ctx, "package_inclusion_billed_separately", entry, line=line,
                amount=line.amount_paise, excluded=True,
            )
        )
    return findings, package_line_ids


def _eligible_daily_cap(limits: PolicyLimits) -> int:
    if limits.room_rent_cap_per_day_paise is not None:
        return limits.room_rent_cap_per_day_paise
    return limits.sum_insured_paise * limits.room_rent_cap_percent_of_si // 100


def _room_citation(ctx: _Ctx, cap: int) -> tuple[str, str, str, str]:
    policy = ctx.policy
    hits = search_policy(
        ctx.db, policy.id, ctx.case.scheme, ctx.case.admission_date, "room rent cap", k=1
    )
    if hits:
        return policy.title, hits[0].section or policy.title, hits[0].version, hits[0].text
    return policy.title, "policy_limits", policy.version, f"room rent cap: {cap} paise/day"


def _room_lines(ctx: _Ctx) -> list[BillLine]:
    return [l for l in ctx.lines if l.category == "room"]


def find_room_rent_cap_breach(ctx: _Ctx) -> list[Finding]:
    """Room line daily rent over the policy cap: `(billed_daily - eligible_daily) × nights`. (FR-11)"""
    rooms = _room_lines(ctx)
    if ctx.limits is None or not rooms:
        return []
    cap = _eligible_daily_cap(ctx.limits)
    breaches = [l for l in rooms if l.rate_paise > cap]
    if not breaches:
        return []
    document, section, version, chunk = _room_citation(ctx, cap)
    return [
        _finding(
            ctx, "room_rent_cap_breach", "sure", document=document, section=section,
            version=version, chunk=chunk, line=l, amount=(l.rate_paise - cap) * l.quantity,
        )
        for l in breaches
    ]


def find_proportionate_deduction(ctx: _Ctx) -> list[Finding]:
    """Estimated insurer deduction when room rent exceeds the cap, per eligible line:
    `payable = (amount * eligible_daily) // actual_daily`, `deduction = amount - payable`.
    Only doctor_fee, nursing, ot and investigation lines; never in any total. (FR-12)"""
    limits = ctx.limits
    rooms = _room_lines(ctx)
    if limits is None or not limits.supports_proportionate_deduction or not rooms:
        return []
    eligible = _eligible_daily_cap(limits)
    actual = sum(l.amount_paise for l in rooms) // sum(l.quantity for l in rooms)
    if actual <= eligible:
        return []
    document, section, version, chunk = _room_citation(ctx, eligible)
    section = f"{section} | FR-12 payable = amount*{eligible}//{actual}"
    findings = []
    for line in ctx.lines:
        if line.category not in DEDUCTION_CATEGORIES:
            continue
        deduction = line.amount_paise - (line.amount_paise * eligible) // actual
        if deduction > 0:
            findings.append(
                _finding(
                    ctx, "estimated_proportionate_deduction", "needs_review", document=document,
                    section=section, version=version, chunk=chunk, line=line, amount=deduction,
                    excluded=True,
                )
            )
    return findings


def find_duplicates(ctx: _Ctx) -> list[Finding]:
    """Same description + rate + service date: one finding per occurrence after the first. (FR-08)"""
    seen: set[tuple] = set()
    findings = []
    for line in ctx.lines:
        key = (" ".join(line.description.lower().split()), line.rate_paise, line.service_date)
        if key in seen:
            findings.append(
                _rule_finding(ctx, "possible_duplicate", "FR-08", line, amount=line.amount_paise)
            )
        else:
            seen.add(key)
    return findings


def _exclusion_query(description: str) -> str:
    words = re.findall(r"[A-Za-z0-9]+", description)
    return " ".join(w for w in words if w.lower() not in BILLING_STOP_WORDS)


def find_unmatched(ctx: _Ctx, matched_line_ids: set[int]) -> list[Finding]:
    """Unmatched lines, in order: vague → `request_itemisation` (FR-14); policy exclusion →
    `possible_non_payable` (FR-13); otherwise `not_checked` (FR-15). Retrieved policy chunks
    are scanned for injection phrases (SEC-06)."""
    policy = ctx.policy
    findings = []
    for line in ctx.lines:
        if line.id in matched_line_ids:
            continue
        if any(r.search(line.description) for r in _VAGUE_RES):
            findings.append(
                _rule_finding(
                    ctx, "request_itemisation", "FR-14", line, amount=line.amount_paise, excluded=True
                )
            )
            continue

        hits = search_policy(
            ctx.db, policy.id, ctx.case.scheme, ctx.case.admission_date,
            _exclusion_query(line.description), k=3,
        )
        for hit in hits:
            if first_injection_pattern(hit.text):
                findings.append(
                    _finding(
                        ctx, "suspicious_instruction_in_document", "needs_review",
                        document=policy.title, section=hit.section or policy.title,
                        version=hit.version, chunk=hit.text, line=line, excluded=True,
                    )
                )
                break

        exclusion = next((h for h in hits if _EXCLUSION_RE.search(h.text)), None)
        if exclusion:
            findings.append(
                _finding(
                    ctx, "possible_non_payable", "needs_review", document=policy.title,
                    section=exclusion.section or policy.title, version=exclusion.version,
                    chunk=exclusion.text, line=line, amount=line.amount_paise,
                )
            )
        else:
            findings.append(
                _rule_finding(
                    ctx, "not_checked", "FR-15", line, amount=line.amount_paise, excluded=True
                )
            )
    return findings


def mark_superseded_for_package(findings: Iterable[Finding], package_line_ids: set[int]) -> None:
    """Once a package is matched, its inclusion findings and any `rate_above_schedule` on its
    procedure or inclusion lines are excluded from totals, so no paise is counted twice. (FR-10, FR-16)"""
    for f in findings:
        if f.type == "package_inclusion_billed_separately" or (
            f.type == "rate_above_schedule" and f.bill_line_id in package_line_ids
        ):
            f.excluded_from_total = True


def run_all_rules(db: Session, case_id: int) -> list[Finding]:
    """Run every deterministic check in a fixed order for the case's current analysis_run,
    keeping at most one finding per (bill_line_id, type). Adds and flushes; the caller commits.
    Raises ValueError if the extraction gate fails (FR-03). (FR-07–FR-16, FR-25, SEC-06)"""
    if not extraction_gate(db, case_id).passed:
        raise ValueError("extraction gate failed")
    ctx = _load_ctx(db, db.get(Case, case_id))

    findings: list[Finding] = []
    keys: set[tuple] = set()

    def add(new: Iterable[Finding]) -> None:
        for f in new:
            key = (f.bill_line_id, f.type)
            if f.bill_line_id is not None and key in keys:
                continue
            keys.add(key)
            findings.append(f)

    add(find_suspicious_in_lines(ctx))
    add(find_rate_above_schedule(ctx))
    package_findings, package_line_ids = find_packages(ctx)
    add(package_findings)
    add(find_room_rent_cap_breach(ctx))
    add(find_proportionate_deduction(ctx))
    add(find_duplicates(ctx))

    matched = {line_id for line_id, entry in ctx.entries.items() if entry is not None}
    matched |= package_line_ids
    if ctx.limits is not None:
        matched |= {l.id for l in _room_lines(ctx)}
    add(find_unmatched(ctx, matched))

    mark_superseded_for_package(findings, package_line_ids)
    db.add_all(findings)
    db.flush()
    return findings


def current_findings(db: Session, case_id: int) -> list[Finding]:
    """Every finding of the case's current analysis_run only (§5). Used by totals, the
    letter, the review queue and the agent's context — never a stale run."""
    case = db.get(Case, case_id)
    stmt = select(Finding).where(
        Finding.case_id == case_id, Finding.analysis_run == case.analysis_run
    )
    return list(db.scalars(stmt))


def _amount_sum(findings: Iterable[Finding]) -> int:
    return sum(f.amount_paise for f in findings if f.amount_paise is not None)


def _capped_per_line_sum(findings: Iterable[Finding]) -> tuple[int, int]:
    """(headline, possibly_also) over non-excluded findings. Each bill line counts once per
    total, at its largest qualifying amount, and its possibly-also share is only what exceeds
    its headline share; findings with no bill line count individually. (FR-16, FR-19, SPEC §5)"""
    headline: dict[int, int] = {}
    possibly: dict[int, int] = {}
    headline_unlined = possibly_unlined = 0
    for f in findings:
        if f.amount_paise is None or f.excluded_from_total:
            continue
        if f.type in HEADLINE_TYPES and f.confidence == "sure":
            by_line, is_headline = headline, True
        elif f.type in POSSIBLY_ALSO_TYPES:
            by_line, is_headline = possibly, False
        else:
            continue
        if f.bill_line_id is None:
            if is_headline:
                headline_unlined += f.amount_paise
            else:
                possibly_unlined += f.amount_paise
        else:
            by_line[f.bill_line_id] = max(by_line.get(f.bill_line_id, 0), f.amount_paise)
    return (
        headline_unlined + sum(headline.values()),
        possibly_unlined
        + sum(max(0, amount - headline.get(line_id, 0)) for line_id, amount in possibly.items()),
    )


def counts_toward_letter_total(f: Finding) -> bool:
    """Approved, not excluded, non-null amount, and a headline or "possibly also" type
    (FR-19) — the single predicate the letter total and the letter's disputed-items
    section both use, so they can never drift apart."""
    return (
        f.status == "approved"
        and not f.excluded_from_total
        and f.amount_paise is not None
        and f.type in HEADLINE_TYPES | POSSIBLY_ALSO_TYPES
    )


def compute_totals(db: Session, case_id: int) -> Totals:
    """Headline (`sure`, not excluded), "possibly also" and separately shown amounts, over the
    current analysis_run only; never folded together, each bill line counted at most once
    per total. (FR-16, FR-31, SPEC §5)"""
    findings = current_findings(db, case_id)
    headline, possibly_also = _capped_per_line_sum(findings)

    def of_type(type_: str) -> list[Finding]:
        return [f for f in findings if f.type == type_]

    return Totals(
        headline_paise=headline,
        possibly_also_paise=possibly_also,
        proportionate_deduction_paise=_amount_sum(of_type("estimated_proportionate_deduction")),
        itemisation_paise=_amount_sum(of_type("request_itemisation")),
        not_checked_paise=_amount_sum(of_type("not_checked")),
        not_checked_count=len(of_type("not_checked")),
    )


def letter_total(db: Session, case_id: int) -> int:
    """Approved headline or "possibly also" findings with a non-null amount and
    `excluded_from_total = false`, current analysis_run only, capped per bill line exactly as
    compute_totals is, so the letter and the UI never disagree. (FR-19, SPEC §5)"""
    return sum(
        _capped_per_line_sum(f for f in current_findings(db, case_id) if counts_toward_letter_total(f))
    )
