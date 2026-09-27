"""Read-only stdio MCP server for a reviewer's own AI client. (FR-22, FR-23, FR-24, NFR-06)

Layering (NFR-07): imports only app.db, app.models, app.rules, app.rag and app.masking
from app/ — never services, routes, letters, llm or agent, so this process has no path
to a write. Never imports or references app.models.CaseIdentity (SEC-11): the only
identity access here is through masking.load_identity, the sanctioned reader.

Every text field in every tool's output is passed through masking.mask_text as a last
line of defence before it leaves the process (FR-24). No tool call opens a session that
outlives it: each tool opens and closes its own via `session_factory()`.

Logging goes to stderr only; nothing here ever calls print() or writes to stdout, since
stdout is the JSON-RPC stdio transport (FR-23).
"""
from __future__ import annotations

import logging
import sys
from datetime import date
from typing import Optional

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations

from app.db import SessionLocal
from app.masking import load_identity, mask_text
from app.models import SCHEMES, Case, Finding
from app.rag import lookup_rate
from app.rules import compute_totals, current_findings

logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
logger = logging.getLogger("billshield.mcp")

# Overridable by tests so each tool opens its own session against a temp DB.
session_factory = SessionLocal

_READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False)

server = MCPServer(
    name="billshield",
    instructions=(
        "Read-only tools for pre-screening BillShield's flagged cases. "
        "No tool can change any record; use the HTTP API's review endpoint for that."
    ),
)


def _mask(text: Optional[str], identity) -> Optional[str]:
    """mask_text passthrough for a possibly-None field (FR-24)."""
    if text is None:
        return None
    return mask_text(text, identity)


def _citation(finding: Finding, identity) -> dict:
    return {
        "document": _mask(finding.citation_document, identity),
        "section": _mask(finding.citation_section, identity),
        "version": _mask(finding.citation_version, identity),
        "chunk": _mask(finding.citation_chunk, identity),
    }


@server.tool(annotations=_READ_ONLY)
def list_flagged_cases() -> dict:
    """List every case with at least one finding in its current analysis run: case id,
    masked patient_ref, scheme, status, finding counts by confidence, and the FR-16
    headline total. Amounts are read from rules.compute_totals, never computed here.
    (FR-22, FR-24)
    """
    with session_factory() as db:
        cases = db.query(Case).order_by(Case.id).all()
        result = []
        for case in cases:
            findings = current_findings(db, case.id)
            if not findings:
                continue
            identity = load_identity(db, case.id)
            counts: dict[str, int] = {}
            for f in findings:
                counts[f.confidence] = counts.get(f.confidence, 0) + 1
            totals = compute_totals(db, case.id)
            result.append(
                {
                    "case_id": case.id,
                    "patient_ref": _mask(case.patient_ref, identity),
                    "scheme": case.scheme,
                    "status": case.status,
                    "finding_counts": counts,
                    "headline_paise": totals.headline_paise,
                }
            )
        return {"cases": result}


@server.tool(annotations=_READ_ONLY)
def get_findings(case_id: int) -> dict:
    """Every finding of the given case's current analysis run: type, confidence, status,
    amount, bill line number, masked explanation and citation. bill_line_id/rate_entry_id
    are included so a caller can check FR-27 traceability. (FR-22, FR-24)
    """
    with session_factory() as db:
        case = db.get(Case, case_id)
        if case is None:
            raise ToolError("case_not_found")
        identity = load_identity(db, case.id)
        findings = current_findings(db, case.id)
        out = []
        for f in findings:
            out.append(
                {
                    "finding_id": f.id,
                    "type": f.type,
                    "confidence": f.confidence,
                    "status": f.status,
                    "amount_paise": f.amount_paise,
                    "excluded_from_total": f.excluded_from_total,
                    "bill_line_id": f.bill_line_id,
                    "bill_line_no": f.bill_line.line_no if f.bill_line is not None else None,
                    "rate_entry_id": f.rate_entry_id,
                    "explanation": _mask(f.explanation, identity),
                    "citation": _citation(f, identity),
                }
            )
        return {
            "case_id": case.id,
            "patient_ref": _mask(case.patient_ref, identity),
            "findings": out,
        }


@server.tool(annotations=_READ_ONLY)
def search_rates(scheme: str, code: str, on_date: str) -> dict:
    """Exact structured rate lookup by scheme, code and effective date (FR-05), read-only.
    on_date is an ISO date (YYYY-MM-DD). (FR-22, FR-24)
    """
    if scheme not in SCHEMES:
        raise ToolError("invalid_scheme")
    try:
        parsed_date = date.fromisoformat(on_date)
    except ValueError:
        raise ToolError("invalid_date")

    with session_factory() as db:
        entry = lookup_rate(db, scheme, code, parsed_date)
        if entry is None:
            return {"found": False}
        return {
            "found": True,
            "code": mask_text(entry.code, None),
            "name": mask_text(entry.name, None),
            "amount_paise": entry.amount_paise,
            "inclusions": entry.inclusions,
            "rate_table": {
                "name": mask_text(entry.rate_table.name, None),
                "version": mask_text(entry.rate_table.version, None),
            },
            "effective_from": entry.effective_from.isoformat(),
            "effective_to": entry.effective_to.isoformat() if entry.effective_to else None,
        }


@server.tool(annotations=_READ_ONLY)
def get_stats() -> dict:
    """Queue-level counts: cases by status, findings by type (current run, all cases),
    and the reviewed/approval ratio (approved / (approved + rejected)). (FR-22, FR-24)
    """
    with session_factory() as db:
        cases_by_status: dict[str, int] = {}
        for case in db.query(Case).all():
            cases_by_status[case.status] = cases_by_status.get(case.status, 0) + 1

        findings_by_type: dict[str, int] = {}
        reviewed = 0
        approved = 0
        for case in db.query(Case).all():
            for f in current_findings(db, case.id):
                findings_by_type[f.type] = findings_by_type.get(f.type, 0) + 1
                if f.status in ("approved", "rejected"):
                    reviewed += 1
                    if f.status == "approved":
                        approved += 1

        approval_rate = round(approved / reviewed, 4) if reviewed else None
        return {
            "cases_by_status": cases_by_status,
            "findings_by_type": findings_by_type,
            "reviewed": reviewed,
            "approved": approved,
            "approval_rate": approval_rate,
        }


if __name__ == "__main__":
    server.run("stdio")
