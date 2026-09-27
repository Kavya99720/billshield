"""Tests for the read-only MCP server (FR-22, FR-23, FR-24, NFR-06, SPEC §13). All data is SYNTHETIC."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import anyio
import pytest
from sqlalchemy.orm import sessionmaker

import mcp_server
from app import rules
from app.db import init_db, make_engine
from app.masking import load_identity, scan
from factories import line, make_policy, make_rate_table, svc_case

REPO_ROOT = Path(__file__).resolve().parent.parent

WRITE_VERBS = ("create", "update", "delete", "approve", "reject", "send")

IDENTITY = dict(
    patient_name="Ravikiran Hegde",
    uhid="UHID-MCP-0007",
    phone="9876543210",
    aadhaar="555566667777",
    address="12 Test Colony, Test City",
)


def _seed(session) -> int:
    """One case with a PHI-bearing line, an unmatched line, and a rate_above_schedule
    finding, plus an explanation manually poisoned with PHI to test the last-line-of-
    defence masking in mcp_server (FR-24)."""
    table = make_rate_table(session, entries=[{"code": "INV01", "amount_paise": 30000}])
    policy = make_policy(session, text="# SYNTHETIC policy\n\nNo exclusions here.\n")
    case = svc_case(
        session,
        policy,
        [
            line("Dressing for Ravikiran Hegde, call 9876543210", rate_paise=185000, code=None),
            line("CBC test", rate_paise=50000, code="INV01"),
        ],
        identity=IDENTITY,
    )
    findings = rules.run_all_rules(session, case.id)
    assert findings  # sanity: rate_above_schedule + not_checked
    poisoned = findings[0]
    poisoned.explanation = (
        "Reviewed for Ravikiran Hegde, UHID-MCP-0007, phone 9876543210 — needs_review."
    )
    session.add(poisoned)
    session.commit()
    return case.id


@pytest.fixture()
def mcp_db(db_engine, monkeypatch):
    monkeypatch.setattr(mcp_server, "session_factory", sessionmaker(bind=db_engine))
    return db_engine


def _call(name: str, args: dict | None = None) -> dict:
    """Call a tool through the in-memory MCP client, exercising real serialization."""
    from mcp.client.client import Client

    async def run():
        async with Client(mcp_server.server) as client:
            result = await client.call_tool(name, args or {})
            assert not result.is_error, result
            text = "".join(c.text for c in result.content if c.type == "text")
            return json.loads(text)

    return anyio.run(run)


def test_fr22_mcp_exposes_four_tools(mcp_db):
    """Exactly 4 tools, each read-only with a JSON object input schema. (FR-22)"""

    async def run():
        from mcp.client.client import Client

        async with Client(mcp_server.server) as client:
            return await client.list_tools()

    result = anyio.run(run)
    names = {t.name for t in result.tools}
    assert names == {"list_flagged_cases", "get_findings", "search_rates", "get_stats"}
    for t in result.tools:
        assert t.input_schema.get("type") == "object"
        assert t.annotations is not None and t.annotations.read_only_hint is True


def test_fr23_mcp_runs_over_stdio(db_engine, tmp_path):
    """The server runs over stdio: a raw JSON-RPC initialize gets a clean first line on
    stdout (no print()/import-time noise ahead of it), then a real mcp.Client over stdio
    can list the 4 tools and complete a round trip. Uses a FILE sqlite db (never
    :memory:), disposed before the subprocess starts so Windows doesn't lock it. (FR-23)
    """
    db_path = tmp_path / "mcp.db"
    file_engine = make_engine(f"sqlite:///{db_path}")
    init_db(file_engine)
    session = sessionmaker(bind=file_engine)()
    _seed(session)
    session.close()
    file_engine.dispose()

    env = {**os.environ, "DATABASE_URL": f"sqlite:///{db_path}"}

    # Raw stdio smoke test: first stdout bytes must be a valid JSON-RPC response, not a
    # stray print() from anything mcp_server imports at module load time.
    proc = subprocess.Popen(
        [sys.executable, str(REPO_ROOT / "mcp_server.py")],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=str(REPO_ROOT),
        env=env,
        text=True,
        bufsize=1,
    )
    try:
        init_request = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2026-03-26",
                "capabilities": {},
                "clientInfo": {"name": "test-client", "version": "0"},
            },
        }
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write(json.dumps(init_request) + "\n")
        proc.stdin.flush()
        first_line = proc.stdout.readline()
        parsed = json.loads(first_line)
        assert parsed["jsonrpc"] == "2.0"
        assert parsed["id"] == 1
    finally:
        proc.stdin.close()
        proc.stdout.close()
        proc.stderr.close()
        proc.terminate()
        proc.wait(timeout=5)

    # Now a full round trip through the real stdio client transport.
    from mcp.client.client import Client
    from mcp.client.stdio import StdioServerParameters

    async def run():
        params = StdioServerParameters(
            command=sys.executable, args=["mcp_server.py"], cwd=str(REPO_ROOT), env=env,
        )
        async with Client(params) as client:
            tools = await client.list_tools()
            names = {t.name for t in tools.tools}
            stats = await client.call_tool("get_stats", {})
            return names, stats

    names, stats = anyio.run(run)
    assert names == {"list_flagged_cases", "get_findings", "search_rates", "get_stats"}
    assert not stats.is_error


def test_fr24_mcp_output_masked(mcp_db):
    """Every tool's output shows patient_ref masked, [PATIENT]/[PHONE]/[UHID] tokens where
    identity would otherwise appear, and never the real name/phone/UHID. (FR-24)
    """
    session = sessionmaker(bind=mcp_db)()
    case_id = _seed(session)
    session.close()

    listed = _call("list_flagged_cases")
    findings = _call("get_findings", {"case_id": case_id})
    stats = _call("get_stats")
    rate = _call("search_rates", {"scheme": "PRIVATE", "code": "INV01", "on_date": "2026-06-01"})

    blob = json.dumps([listed, findings, stats, rate])
    assert "Ravikiran" not in blob
    assert "Hegde" not in blob
    assert "9876543210" not in blob
    assert "UHID-MCP-0007" not in blob
    assert "555566667777" not in blob
    assert "Test Colony" not in blob

    assert "[PATIENT]" in blob
    assert "[PHONE]" in blob
    assert "[UHID]" in blob

    case_entry = next(c for c in listed["cases"] if c["case_id"] == case_id)
    assert case_entry["patient_ref"]  # opaque ref is present and untouched by masking
    assert "Ravikiran" not in case_entry["patient_ref"]

    identity_fields = {"patient_name", "uhid", "phone", "aadhaar", "address", "date_of_birth"}
    for tool_output in (listed, findings, stats, rate):
        assert identity_fields.isdisjoint(_all_keys(tool_output))


def _all_keys(obj) -> set[str]:
    keys: set[str] = set()
    if isinstance(obj, dict):
        keys |= set(obj.keys())
        for v in obj.values():
            keys |= _all_keys(v)
    elif isinstance(obj, list):
        for v in obj:
            keys |= _all_keys(v)
    return keys


def test_nfr06_mcp_read_only_no_phi(mcp_db):
    """No tool name contains a write verb, and scan() finds no PHI kind left in any tool's
    output for the seeded case (name/UHID/phone/Aadhaar/email/address). (NFR-06)
    """
    session = sessionmaker(bind=mcp_db)()
    case_id = _seed(session)

    async def list_names():
        from mcp.client.client import Client

        async with Client(mcp_server.server) as client:
            result = await client.list_tools()
            return [(t.name, t.description or "") for t in result.tools]

    for name, _description in anyio.run(list_names):
        lowered = name.lower()
        assert not any(verb in lowered for verb in WRITE_VERBS), name

    identity = load_identity(session, case_id)
    for output in (
        _call("list_flagged_cases"),
        _call("get_findings", {"case_id": case_id}),
        _call("get_stats"),
        _call("search_rates", {"scheme": "PRIVATE", "code": "INV01", "on_date": "2026-06-01"}),
    ):
        text = json.dumps(output)
        assert scan(text, identity) == []
    session.close()
