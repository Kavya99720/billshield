"""Dispute letter drafting and view-time PHI fill. (FR-19, SEC-09, SEC-11)

Layering (NFR-07): this module imports only app.rules, app.masking and app.models from
app/, never app.llm or app.agent — the letter is drafted from findings already computed
by rules.py and is never sent to the LLM (SEC-09). Together with app/masking.py, this is
the only module allowed to read case_identity (SEC-11) — via render_for_view() below.

The letter is generation only: BillShield never sends it (FR-19, POLICY §4).
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from app import rules
from app.masking import load_identity, mask_text
from app.models import Case, CaseIdentity, Finding, Letter, FINDING_TYPES

DRAFT_FOOTER = (
    "This is a draft. BillShield does not send letters; please review and send it yourself."
)

# Plain-English phrase for every finding type (FR-19). Keys are exactly models.FINDING_TYPES.
FINDING_TYPE_WORDS = {
    "rate_above_schedule": "Charged above the scheduled rate",
    "package_overcharge": "Package billed above the package rate",
    "package_inclusion_billed_separately": "Item billed separately despite being included in the package",
    "package_match_needs_review": "Package match needs review",
    "room_rent_cap_breach": "Room rent above the eligible daily cap",
    "estimated_proportionate_deduction": "Estimated proportionate deduction (insurer-side, not a hospital overcharge)",
    "possible_duplicate": "Possible duplicate charge",
    "possible_non_payable": "Possibly non-payable under the policy",
    "request_itemisation": "Vague or unitemised charge — itemisation requested",
    "not_checked": "Not checked against a rate or policy",
    "suspicious_instruction_in_document": "Suspicious instruction-like text found in the document",
}


class NoApprovedFindings(Exception):
    """Raised when a letter is requested for a case with no approved finding in the
    current analysis_run. (FR-19; routes/services map this to a 409, §12)"""

    def __init__(self, case_id: int):
        super().__init__(f"No approved findings on case {case_id}")
        self.case_id = case_id


def _group_indian(digits: str) -> str:
    """Indian digit grouping of a non-negative integer's digit string: last 3 digits,
    then groups of 2 (e.g. "125050" -> "1,25,050"). (FR-19)"""
    if len(digits) <= 3:
        return digits
    last3, rest = digits[-3:], digits[:-3]
    groups: list[str] = []
    while len(rest) > 2:
        groups.insert(0, rest[-2:])
        rest = rest[:-2]
    if rest:
        groups.insert(0, rest)
    return ",".join(groups) + "," + last3


def format_rupees(paise: int) -> str:
    """Format integer paise as rupees with Indian digit grouping, integer arithmetic only
    (`//`, `%`). E.g. 125050 -> "Rs 1,250.50". (FR-19, money policy: no floats)"""
    if not isinstance(paise, int) or isinstance(paise, bool):
        raise TypeError("format_rupees requires an int amount in paise")
    if paise < 0:
        raise ValueError("format_rupees requires a non-negative amount")
    rupees, sub_paise = paise // 100, paise % 100
    return f"Rs {_group_indian(str(rupees))}.{sub_paise:02d}"


def _citation(f: Finding) -> str:
    parts = [f.citation_document, f.citation_section, f.citation_version]
    text = " / ".join(parts)
    if f.citation_chunk:
        text += f" / {f.citation_chunk}"
    return text


def _line_label(f: Finding) -> str:
    if f.bill_line is not None:
        return f"Line {f.bill_line.line_no} ({f.bill_line.description})"
    return "Package-level"


def _entry(f: Finding, *, informational: bool) -> str:
    if f.amount_paise is None:
        amount_line = "Amount: not applicable"
    elif informational:
        amount_line = f"Amount: {format_rupees(f.amount_paise)} (not added to the total)"
    else:
        amount_line = f"Amount: {format_rupees(f.amount_paise)}"
    explanation = f.explanation or "No AI explanation (rules-only)."
    return "\n".join(
        [
            f"{_line_label(f)}: {FINDING_TYPE_WORDS[f.type]}",
            f"  {amount_line}",
            f"  Explanation: {explanation}",
            f"  Citation: {_citation(f)}",
        ]
    )


def _sort_key(f: Finding) -> tuple[int, str]:
    return (f.bill_line.line_no if f.bill_line is not None else 0, f.type)


def render_letter(db: Session, case_id: int) -> str:
    """Build the masked dispute letter text from approved findings of the case's current
    analysis_run only. Stored text keeps tokens such as [PATIENT]/[UHID] (SEC-09) — real
    identity is never read here. (FR-19)"""
    case = db.get(Case, case_id)
    approved = [f for f in rules.current_findings(db, case_id) if f.status == "approved"]
    if not approved:
        raise NoApprovedFindings(case_id)

    counted = sorted((f for f in approved if rules.counts_toward_letter_total(f)), key=_sort_key)
    informational = sorted(
        (f for f in approved if not rules.counts_toward_letter_total(f)), key=_sort_key
    )

    sections = [
        "DRAFT dispute letter",
        "",
        "Patient: [PATIENT]",
        "UHID: [UHID]",
        f"Case reference: {case.patient_ref}",
        f"Scheme: {case.scheme}",
        "",
        "Disputed items",
        "--------------",
    ]
    sections.append("\n\n".join(_entry(f, informational=False) for f in counted) or "None.")
    sections += [
        "",
        "For your information (not added to the total)",
        "----------------------------------------------",
    ]
    sections.append(
        "\n\n".join(_entry(f, informational=True) for f in informational) or "None."
    )
    sections += [
        "",
        f"Total disputed: {format_rupees(rules.letter_total(db, case_id))}",
        "",
        DRAFT_FOOTER,
    ]

    body = "\n".join(sections)
    # Defence in depth (SEC-09): explanations and descriptions are untrusted/reviewer-edited
    # text, so mask again before storage. mask_text is idempotent, so the literal
    # [PATIENT]/[UHID] tokens above are left unchanged.
    return mask_text(body, load_identity(db, case_id))


def render_for_view(db: Session, letter: Letter) -> str:
    """Substitute real case_identity values into stored (masked) letter text, for the
    GET /cases/{case_id}/letter response only — never persisted, never sent to the LLM.
    Together with masking.load_identity, this is the only other case_identity reader
    (SEC-09, SEC-11)."""
    identity = db.get(CaseIdentity, letter.case_id)
    text = letter.content
    if identity is None:
        return text
    if identity.patient_name:
        text = text.replace("[PATIENT]", identity.patient_name)
    if identity.uhid:
        text = text.replace("[UHID]", identity.uhid)
    return text
