"""SPEC §13 functional tests (fake LLM only, offline; NFR-02). All data is SYNTHETIC."""
import inspect
import io
import json
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app import masking, services
from app.extract import ExtractionError, categorise, extract_json, extract_pdf, rupees_to_paise
from app.letters import DRAFT_FOOTER, NoApprovedFindings, format_rupees, render_letter
from app.llm import FakeProvider
from app.models import AgentMemory, AuditEvent, Case, Finding
from app.rag import lookup_rate, search_policy
from app.rules import (
    check_arithmetic,
    compute_totals,
    current_findings,
    extraction_gate,
    letter_total,
    run_all_rules,
)
from conftest import actor_headers, api_headers
from factories import (
    ADMISSION,
    DAY2,
    analyse_success,
    entry,
    line,
    line_id,
    make_case,
    make_policy,
    make_rate_table,
    of_type,
    queue_steps,
    recall_step,
    submit_step,
    svc_case,
)

SAMPLE_BILLS = Path(__file__).resolve().parent.parent / "samples" / "bills"


def _pdf_escape(text: str) -> str:
    return text.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")


def _tiny_pdf(lines: list[str]) -> bytes:
    """Hand-write a minimal one-page, text-based PDF (Helvetica, one Tj per line). No new
    dependency; used to exercise extract_pdf's deterministic path offline. (FR-02)"""
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /Resources << /Font << /F1 4 0 R >> >>"
        b" /MediaBox [0 0 612 792] /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    parts = []
    y = 720
    for text_line in lines:
        parts.append(f"BT /F1 10 Tf 40 {y} Td ({_pdf_escape(text_line)}) Tj ET".encode("latin-1"))
        y -= 14
    content = b"\n".join(parts)
    objs.append(b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream")

    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objs, start=1):
        offsets.append(out.tell())
        out.write(f"{i} 0 obj\n".encode())
        out.write(obj)
        out.write(b"\nendobj\n")
    xref_offset = out.tell()
    n = len(objs) + 1
    out.write(f"xref\n0 {n}\n".encode())
    out.write(b"0000000000 65535 f \n")
    for off in offsets:
        out.write(f"{off:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {n} /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF".encode())
    return out.getvalue()


def test_fr05_rate_lookup_is_exact_code_match(db_session):
    pmjay = make_rate_table(db_session, "PMJAY", [{"code": "SG039A", "amount_paise": 2_250_000}])
    cghs = make_rate_table(db_session, "CGHS", [{"code": "SG039A", "amount_paise": 1_800_000}])
    on = date(2026, 6, 1)

    assert lookup_rate(db_session, "PMJAY", "SG039A", on).id == entry(pmjay, "SG039A").id

    for near_miss in ("SG039", "sg039a", "SG039A ", "SG039B"):
        assert lookup_rate(db_session, "PMJAY", near_miss, on) is None

    assert lookup_rate(db_session, "PMJAY", "SG039A", date(2025, 12, 31)) is None
    assert lookup_rate(db_session, "PMJAY", "SG039A", date(2027, 1, 1)) is None

    assert lookup_rate(db_session, "CGHS", "SG039A", on).id == entry(cghs, "SG039A").id


POLICY_A = """# SYNTHETIC Policy A

## Room rent
Room rent cap is one percent of the sum insured per day.

## Exclusions
Cosmetic procedures and dental treatment are not payable.
"""

POLICY_B = """# SYNTHETIC Policy B

## Room rent
Room rent cap is two percent of the sum insured per day. Room rent above the cap is not payable.

## Exclusions
Cosmetic procedures, spectacles and hearing aids are excluded.
"""


def test_fr06_policy_search_scoped_to_case_doc(db_session):
    policy_a = make_policy(db_session, POLICY_A, title="policy_a")
    policy_b = make_policy(db_session, POLICY_B, title="policy_b")
    b_chunk_ids = {c.id for c in policy_b.policy_chunks}
    on = date(2026, 6, 1)

    hits = search_policy(db_session, policy_a.id, "PRIVATE", on, "room rent cap")
    assert hits
    assert all(h.chunk_id not in b_chunk_ids for h in hits)
    assert {h.chunk_id for h in hits} <= {c.id for c in policy_a.policy_chunks}
    assert hits[0].section == "Room rent"
    assert hits[0].version == "v1"

    assert search_policy(db_session, policy_a.id, "PRIVATE", on, "xylophone") == []
    assert search_policy(db_session, policy_a.id, "CGHS", on, "room rent cap") == []
    assert search_policy(db_session, policy_a.id, "PRIVATE", date(2027, 1, 1), "room rent cap") == []


def test_fr07_arithmetic_mismatch_triggers_extraction_gate(db_session):
    policy = make_policy(db_session)
    lines = [line("X-ray chest", 50_000), line("CBC", 30_000, quantity=2)]

    assert extraction_gate(db_session, make_case(db_session, policy, lines).id).passed

    bad_line = make_case(db_session, policy, [line("X-ray chest", 50_000, amount_paise=60_000)])
    result = extraction_gate(db_session, bad_line.id)
    assert not result.passed
    assert result.reasons == ["line 1: quantity x rate != amount (1 x 50000 != 60000)"]

    at_tolerance = make_case(db_session, policy, lines, bill_total_paise=110_000 + 100)
    assert extraction_gate(db_session, at_tolerance.id).passed

    over_tolerance = make_case(db_session, policy, lines, bill_total_paise=110_000 + 101)
    result = extraction_gate(db_session, over_tolerance.id)
    assert not result.passed
    assert result.reasons == ["sum of lines 110000 != bill total 110101 (tolerance 100)"]

    with pytest.raises(ValueError):
        run_all_rules(db_session, over_tolerance.id)
    assert db_session.scalars(select(Finding)).all() == []


def test_fr08_duplicate_same_day_flagged(db_session):
    policy = make_policy(db_session)
    case = make_case(
        db_session,
        policy,
        [
            line("Inj Ceftriaxone 1g", 50_000),
            line("Inj Ceftriaxone 1g", 50_000),
            line("inj  ceftriaxone 1G", 50_000),
            line("Inj Ceftriaxone 1g", 50_000, service_date=DAY2),
            line("Inj Ceftriaxone 1g", 60_000),
        ],
    )

    dups = of_type(run_all_rules(db_session, case.id), "possible_duplicate")

    assert [f.bill_line_id for f in dups] == [line_id(case, 2), line_id(case, 3)]
    assert [f.amount_paise for f in dups] == [50_000, 50_000]
    assert all(f.confidence == "needs_review" and not f.excluded_from_total for f in dups)
    assert all(f.citation_section == "FR-08" for f in dups)


PACKAGES = [
    {"code": "PKG-CHOLE", "amount_paise": 3_000_000, "inclusions": ["ward", "nursing", "consumables"]},
    {"code": "PKG-HERNIA", "amount_paise": 2_500_000, "inclusions": ["ward"]},
]


def test_fr09_package_match_by_code_only(db_session):
    table = make_rate_table(db_session, entries=PACKAGES)
    chole = entry(table, "PKG-CHOLE")
    policy = make_policy(db_session)

    matched = make_case(
        db_session,
        policy,
        [
            line("Laparoscopic cholecystectomy", 2_800_000, code="PKG-CHOLE", category="ot"),
            line("General ward charges", 150_000, quantity=2),
            line("Nursing charges", 50_000, quantity=2),
        ],
    )
    [pkg] = of_type(run_all_rules(db_session, matched.id), "package_overcharge")
    assert pkg.amount_paise == 2_800_000 + 300_000 + 100_000 - 3_000_000 == 200_000
    assert pkg.confidence == "sure"
    assert pkg.bill_line_id == line_id(matched, 1)
    assert pkg.rate_entry_id == chole.id
    assert (pkg.citation_document, pkg.citation_section, pkg.citation_version) == (
        table.name, "PKG-CHOLE", table.version
    )

    by_case_code = make_case(
        db_session,
        policy,
        [
            line("Laparoscopic cholecystectomy", 2_900_000, code="PKG-CHOLE", category="ot"),
            line("Hernia mesh repair", 100_000, code="PKG-HERNIA"),
            line("General ward charges", 200_000),
        ],
        package_code="PKG-CHOLE",
    )
    findings = run_all_rules(db_session, by_case_code.id)
    assert of_type(findings, "package_match_needs_review") == []
    [pkg] = of_type(findings, "package_overcharge")
    assert pkg.amount_paise == 100_000
    assert pkg.rate_entry_id == chole.id

    two_codes = make_case(
        db_session,
        policy,
        [
            line("Laparoscopic cholecystectomy", 2_800_000, code="PKG-CHOLE", category="ot"),
            line("Hernia repair", 2_400_000, code="PKG-HERNIA", category="ot"),
        ],
    )
    findings = run_all_rules(db_session, two_codes.id)
    assert of_type(findings, "package_overcharge") == []
    [review] = of_type(findings, "package_match_needs_review")
    assert review.citation_section == "candidates: PKG-CHOLE, PKG-HERNIA"
    assert review.bill_line_id == line_id(two_codes, 1)
    assert review.amount_paise is None
    assert review.confidence == "needs_review"
    assert (review.citation_document, review.citation_version) == (table.name, table.version)

    no_code = make_case(
        db_session,
        policy,
        [
            line("Laparoscopic cholecystectomy", 3_500_000, category="ot"),
            line("General ward charges", 150_000),
        ],
    )
    findings = run_all_rules(db_session, no_code.id)
    assert of_type(findings, "package_overcharge") == []
    assert of_type(findings, "package_inclusion_billed_separately") == []
    [review] = of_type(findings, "package_match_needs_review")
    assert review.citation_section == "no package code"
    assert review.bill_line_id == line_id(no_code, 1)
    assert review.amount_paise is None


def test_fr10_package_inclusion_billed_separately(db_session):
    table = make_rate_table(db_session, entries=PACKAGES)
    chole = entry(table, "PKG-CHOLE")
    case = make_case(
        db_session,
        make_policy(db_session),
        [
            line("Laparoscopic cholecystectomy", 2_800_000, code="PKG-CHOLE", category="ot"),
            line("General ward charges", 150_000, quantity=2),
            line("Nursing charges", 50_000, quantity=2),
            line("Tab Paracetamol 500mg", 2_000, quantity=10, category="medicine"),
        ],
    )

    inclusions = of_type(run_all_rules(db_session, case.id), "package_inclusion_billed_separately")

    assert [f.bill_line_id for f in inclusions] == [line_id(case, 2), line_id(case, 3)]
    assert [f.amount_paise for f in inclusions] == [300_000, 100_000]
    for f in inclusions:
        assert f.confidence == "sure"
        assert f.excluded_from_total is True
        assert f.rate_entry_id == chole.id
        assert f.citation_section == "PKG-CHOLE"
    assert compute_totals(db_session, case.id).headline_paise == 200_000


ROOM_POLICY = """# SYNTHETIC Room Policy

## Room rent
Room rent cap: room rent is payable up to the eligible daily limit.
"""


def test_fr11_room_rent_cap_breach(db_session):
    per_day = make_policy(
        db_session, ROOM_POLICY, title="per_day", limits={"room_rent_cap_per_day_paise": 500_000}
    )
    case = make_case(
        db_session,
        per_day,
        [
            line("Private room", 650_000, quantity=3, category="room"),
            line("Semi-private room", 400_000, category="room"),
        ],
    )
    [breach] = of_type(run_all_rules(db_session, case.id), "room_rent_cap_breach")
    assert breach.amount_paise == (650_000 - 500_000) * 3 == 450_000
    assert breach.bill_line_id == line_id(case, 1)
    assert breach.confidence == "sure"
    assert breach.citation_section == "Room rent"
    assert breach.citation_chunk == (
        "## Room rent\n\nRoom rent cap: room rent is payable up to the eligible daily limit."
    )

    percent = make_policy(
        db_session,
        title="percent",
        limits={"room_rent_cap_percent_of_si": 1, "sum_insured_paise": 50_000_000},
    )
    case = make_case(db_session, percent, [line("Private room", 700_000, quantity=2, category="room")])
    [breach] = of_type(run_all_rules(db_session, case.id), "room_rent_cap_breach")
    assert breach.amount_paise == (700_000 - 500_000) * 2 == 400_000
    assert breach.citation_section == "policy_limits"
    assert breach.citation_chunk == "room rent cap: 500000 paise/day"

    under = make_case(db_session, percent, [line("Ward bed", 500_000, quantity=2, category="room")])
    assert of_type(run_all_rules(db_session, under.id), "room_rent_cap_breach") == []


def test_fr12_proportionate_deduction_excluded_from_total(db_session):
    lines = [
        line("Private room", 1_000_000, quantity=2, category="room"),
        line("Surgeon visit", 300_001, category="doctor_fee"),
        line("Nursing care", 99_999, category="nursing"),
        line("Tab Pantoprazole", 200_000, category="medicine"),
        line("Knee implant", 500_000, category="implant"),
        line("Visit", 100_000),
    ]
    policy = make_policy(
        db_session,
        limits={"room_rent_cap_per_day_paise": 500_000, "supports_proportionate_deduction": True},
    )
    case = make_case(db_session, policy, lines)

    deductions = of_type(run_all_rules(db_session, case.id), "estimated_proportionate_deduction")

    # payable = amount * 500000 // 1000000 (floor); deduction = amount - payable
    assert [f.bill_line_id for f in deductions] == [line_id(case, 2), line_id(case, 3)]
    assert [f.amount_paise for f in deductions] == [300_001 - 150_000, 99_999 - 49_999]
    assert [f.amount_paise for f in deductions] == [150_001, 50_000]
    for f in deductions:
        assert f.confidence == "needs_review"
        assert f.excluded_from_total is True
        assert f.citation_section == "policy_limits | FR-12 payable = amount*500000//1000000"

    totals = compute_totals(db_session, case.id)
    assert totals.headline_paise == (1_000_000 - 500_000) * 2 == 1_000_000
    assert totals.proportionate_deduction_paise == 200_001
    assert totals.possibly_also_paise == 0

    no_support = make_policy(
        db_session, title="no_support", limits={"room_rent_cap_per_day_paise": 500_000}
    )
    other = make_case(db_session, no_support, lines)
    assert of_type(run_all_rules(db_session, other.id), "estimated_proportionate_deduction") == []


EXCLUSION_POLICY = """# SYNTHETIC Exclusion Policy

## Exclusions
Cosmetic procedures, hearing aids and spectacles are excluded from cover.

## Room rent
Room rent is payable up to the cap.
"""


def test_fr13_exclusion_match_possible_non_payable(db_session):
    policy = make_policy(db_session, EXCLUSION_POLICY, title="SYNTHETIC exclusions")
    case = make_case(
        db_session,
        policy,
        [
            line("Spectacles frame", 250_000),
            line("Room charges extra", 80_000),
            line("Consultation charges", 60_000),
        ],
    )

    findings = run_all_rules(db_session, case.id)

    [npay] = of_type(findings, "possible_non_payable")
    assert npay.bill_line_id == line_id(case, 1)
    assert npay.amount_paise == 250_000
    assert npay.confidence == "needs_review"
    assert npay.excluded_from_total is False
    assert (npay.citation_document, npay.citation_section, npay.citation_version) == (
        "SYNTHETIC exclusions", "Exclusions", "v1"
    )
    assert npay.citation_chunk == (
        "## Exclusions\n\nCosmetic procedures, hearing aids and spectacles are excluded from cover."
    )
    assert [f.bill_line_id for f in of_type(findings, "not_checked")] == [
        line_id(case, 2), line_id(case, 3)
    ]
    assert compute_totals(db_session, case.id).possibly_also_paise == 250_000


def test_fr14_vague_line_request_itemisation(db_session):
    case = make_case(
        db_session,
        make_policy(db_session, EXCLUSION_POLICY),
        [
            line("Misc charges", 12_000),
            line("Sundries", 3_400),
            line("Unitemised service charges", 50_000),
            line("Other consumables", 7_000),
        ],
    )

    findings = run_all_rules(db_session, case.id)

    items = of_type(findings, "request_itemisation")
    assert [f.bill_line_id for f in items] == [line_id(case, n) for n in (1, 2, 3)]
    assert [f.amount_paise for f in items] == [12_000, 3_400, 50_000]
    assert all(f.confidence == "needs_review" and f.excluded_from_total for f in items)
    assert [f.bill_line_id for f in of_type(findings, "not_checked")] == [line_id(case, 4)]
    assert of_type(findings, "possible_non_payable") == []

    totals = compute_totals(db_session, case.id)
    assert totals.itemisation_paise == 65_400
    assert totals.headline_paise == 0
    assert totals.possibly_also_paise == 0


def test_fr15_unmatched_line_not_checked(db_session):
    make_rate_table(db_session, entries=[{"code": "INV01", "amount_paise": 40_000}])
    case = make_case(
        db_session,
        make_policy(db_session),
        [
            line("CBC", 40_000, code="INV01"),
            line("Physiotherapy session", 80_000, quantity=2),
            line("Diet consultation", 50_000),
        ],
    )

    findings = run_all_rules(db_session, case.id)

    assert all(f.bill_line_id != line_id(case, 1) for f in findings)
    not_checked = of_type(findings, "not_checked")
    assert [f.bill_line_id for f in not_checked] == [line_id(case, 2), line_id(case, 3)]
    assert [f.amount_paise for f in not_checked] == [160_000, 50_000]
    assert all(f.confidence == "needs_review" and f.excluded_from_total for f in not_checked)

    totals = compute_totals(db_session, case.id)
    assert (totals.not_checked_count, totals.not_checked_paise) == (2, 210_000)
    assert (totals.headline_paise, totals.possibly_also_paise) == (0, 0)


def test_fr16_overcharge_total_no_double_counting(db_session):
    make_rate_table(
        db_session,
        entries=[
            {"code": "PKG-CHOLE", "amount_paise": 3_000_000, "inclusions": ["ward", "nursing"]},
            {"code": "NUR01", "amount_paise": 40_000},
        ],
    )
    policy = make_policy(db_session, limits={"room_rent_cap_per_day_paise": 500_000})
    case = make_case(
        db_session,
        policy,
        [
            line("Laparoscopic cholecystectomy", 2_950_000, code="PKG-CHOLE", category="ot"),
            line("Nursing care", 50_000, quantity=2, code="NUR01"),
            line("Private room", 600_000, quantity=2, category="room"),
            line("Inj Pantoprazole 40mg", 20_000),
            line("Inj Pantoprazole 40mg", 20_000),
        ],
    )

    findings = run_all_rules(db_session, case.id)

    [pkg] = of_type(findings, "package_overcharge")
    assert pkg.amount_paise == 2_950_000 + 100_000 - 3_000_000 == 50_000
    [rate] = of_type(findings, "rate_above_schedule")
    assert rate.amount_paise == (50_000 - 40_000) * 2 == 20_000
    assert rate.bill_line_id == line_id(case, 2)
    assert rate.excluded_from_total is True
    [incl] = of_type(findings, "package_inclusion_billed_separately")
    assert (incl.amount_paise, incl.excluded_from_total) == (100_000, True)
    [room] = of_type(findings, "room_rent_cap_breach")
    assert room.amount_paise == 200_000
    [dup] = of_type(findings, "possible_duplicate")
    assert dup.amount_paise == 20_000

    totals = compute_totals(db_session, case.id)
    assert totals.headline_paise == 50_000 + 200_000 == 250_000
    assert totals.possibly_also_paise == 20_000


def test_fr31_summary_card_matches_fr16_total(db_session, api):
    """GET /cases/{id} and POST /analyse expose rules.compute_totals as `totals`, so the
    summary card headline equals the FR-16 headline total, with the "possibly also" and
    the deduction/itemisation/not_checked amounts shown separately, never folded in.
    Before any findings exist, totals is populated but zeroed. (FR-31)"""
    make_rate_table(db_session, scheme="PRIVATE", entries=[{"code": "PROC1", "amount_paise": 100_000}])
    policy = make_policy(db_session, scheme="PRIVATE")

    fresh = svc_case(db_session, policy, [line("Consultation", 100_000, code="PROC1")])
    r = api.get(f"/cases/{fresh.id}", headers=api_headers())
    zero_totals = r.json()["totals"]
    assert zero_totals == {
        "headline_paise": 0, "possibly_also_paise": 0, "proportionate_deduction_paise": 0,
        "itemisation_paise": 0, "not_checked_paise": 0, "not_checked_count": 0,
    }

    case = svc_case(
        db_session, policy,
        [
            line("Consultation", 150_000, code="PROC1"),
            line("Misc charges", 20_000),
            line("Unrecognised device fee", 30_000),
        ],
    )
    uploader = actor_headers(api, db_session, "uploader-1", role="uploader")
    forced_fail = FakeProvider()
    forced_fail.time_out()
    forced_fail.time_out()
    api.app.state.provider = forced_fail
    r_partial = api.post(f"/cases/{case.id}/analyse", headers=uploader)
    assert r_partial.status_code == 503  # AI-06: rules findings already computed and committed

    finding_ids = [f["id"] for f in api.get(f"/cases/{case.id}", headers=api_headers()).json()["findings"]]
    ok = FakeProvider()
    queue_steps(ok, recall_step(), submit_step(finding_ids))
    api.app.state.provider = ok
    r_analyse = api.post(f"/cases/{case.id}/analyse", headers=uploader)
    assert r_analyse.status_code == 200
    expected = compute_totals(db_session, case.id)
    assert r_analyse.json()["totals"]["headline_paise"] == expected.headline_paise > 0

    r = api.get(f"/cases/{case.id}", headers=api_headers())
    assert r.status_code == 200
    body_totals = r.json()["totals"]
    assert body_totals == {
        "headline_paise": expected.headline_paise,
        "possibly_also_paise": expected.possibly_also_paise,
        "proportionate_deduction_paise": expected.proportionate_deduction_paise,
        "itemisation_paise": expected.itemisation_paise,
        "not_checked_paise": expected.not_checked_paise,
        "not_checked_count": expected.not_checked_count,
    }


def test_fr25_rate_above_schedule_amount(db_session):
    table = make_rate_table(
        db_session,
        entries=[{"code": "INV01", "amount_paise": 40_000}, {"code": "INV02", "amount_paise": 30_000}],
    )
    case = make_case(
        db_session,
        make_policy(db_session),
        [
            line("CBC", 45_000, quantity=3, code="INV01"),
            line("LFT", 30_000, code="INV02"),
            line("LFT repeat", 25_000, code="INV02", service_date=DAY2),
        ],
    )

    [f] = of_type(run_all_rules(db_session, case.id), "rate_above_schedule")

    assert f.amount_paise == (45_000 - 40_000) * 3 == 15_000
    assert f.bill_line_id == line_id(case, 1)
    assert f.rate_entry_id == entry(table, "INV01").id
    assert f.confidence == "sure"
    assert f.excluded_from_total is False
    assert (f.citation_document, f.citation_section, f.citation_version, f.citation_chunk) == (
        table.name, "INV01", table.version, None
    )
    assert compute_totals(db_session, case.id).headline_paise == 15_000
    assert ADMISSION == case.admission_date


def test_fr19_letter_uses_approved_findings_only(db_session):
    """The letter is drafted from approved findings of the current run only: rejected and
    still-proposed findings are excluded, approved informational findings are listed but
    never totalled, and the letter total equals rules.letter_total. (FR-19)"""
    make_rate_table(
        db_session,
        entries=[{"code": "INV01", "amount_paise": 40_000}, {"code": "INV02", "amount_paise": 60_000}],
    )
    policy = make_policy(db_session, EXCLUSION_POLICY, title="SYNTHETIC exclusions")
    case = make_case(
        db_session,
        policy,
        [
            line("CBC", 50_000, code="INV01"),  # 1: rate_above_schedule, approved -> counted
            line("XRAY", 90_000, code="INV02"),  # 2: rate_above_schedule, left proposed
            line("Inj Pantoprazole 40mg", 20_000),  # 3: duplicate original
            line("Inj Pantoprazole 40mg", 20_000),  # 4: possible_duplicate, approved -> counted
            line("Spectacles frame", 250_000),  # 5: possible_non_payable, rejected
            line("Misc charges", 5_000),  # 6: request_itemisation, approved -> informational
            line("Diet consultation", 30_000),  # 7: not_checked, approved -> informational
        ],
    )

    findings = run_all_rules(db_session, case.id)

    rate_findings = of_type(findings, "rate_above_schedule")
    rate_counted = next(f for f in rate_findings if f.bill_line_id == line_id(case, 1))
    rate_proposed = next(f for f in rate_findings if f.bill_line_id == line_id(case, 2))
    [dup] = of_type(findings, "possible_duplicate")
    [npay] = of_type(findings, "possible_non_payable")
    [itemisation] = of_type(findings, "request_itemisation")
    not_checked = next(
        f for f in of_type(findings, "not_checked") if f.bill_line_id == line_id(case, 7)
    )

    rate_counted.status, rate_counted.explanation = "approved", "EXPL-RATE-COUNTED"
    rate_proposed.explanation = "EXPL-RATE-PROPOSED"  # left "proposed"
    dup.status, dup.explanation = "approved", "EXPL-DUP-COUNTED"
    npay.status, npay.explanation = "rejected", "EXPL-NPAY-REJECTED"
    itemisation.status, itemisation.explanation = "approved", "EXPL-ITEMISATION-INFO"
    not_checked.status, not_checked.explanation = "approved", "EXPL-NOTCHECKED-INFO"

    # An approved finding on a stale analysis_run must never appear in the letter.
    stale = Finding(
        case_id=case.id,
        analysis_run=case.analysis_run - 1,
        bill_line_id=line_id(case, 1),
        type="possible_non_payable",
        confidence="needs_review",
        amount_paise=1_234,
        citation_document="BillShield rules",
        citation_section="FR-13",
        citation_version="2026-09-26",
        explanation="EXPL-STALE-RUN",
        status="approved",
    )
    db_session.add(stale)
    db_session.flush()

    text = render_letter(db_session, case.id)

    assert "EXPL-RATE-COUNTED" in text
    assert "EXPL-DUP-COUNTED" in text
    assert "EXPL-RATE-PROPOSED" not in text
    assert "EXPL-NPAY-REJECTED" not in text
    assert "EXPL-STALE-RUN" not in text

    info_heading = "For your information (not added to the total)"
    assert info_heading in text
    disputed_text, info_text = text.split(info_heading, 1)
    assert "EXPL-ITEMISATION-INFO" not in disputed_text and "EXPL-ITEMISATION-INFO" in info_text
    assert "EXPL-NOTCHECKED-INFO" not in disputed_text and "EXPL-NOTCHECKED-INFO" in info_text

    assert format_rupees(rate_counted.amount_paise) in disputed_text
    assert format_rupees(dup.amount_paise) in disputed_text
    assert rate_counted.citation_section in disputed_text

    total = rate_counted.amount_paise + dup.amount_paise
    assert letter_total(db_session, case.id) == total
    assert f"Total disputed: {format_rupees(total)}" in text

    assert text.rstrip().endswith(DRAFT_FOOTER)

    # No approved findings at all -> NoApprovedFindings.
    empty_case = make_case(db_session, policy, [line("CBC", 50_000, code="INV01")])
    run_all_rules(db_session, empty_case.id)
    with pytest.raises(NoApprovedFindings):
        render_letter(db_session, empty_case.id)


def test_fr02_extracts_structured_lines():
    """Deterministic JSON/PDF parsing, rupee-to-paise conversion, category mapping, and the
    LLM fallback for messy columns — fallback output still passes the FR-03 gate. (FR-02)"""
    clean = extract_json(json.loads((SAMPLE_BILLS / "clean_bill.json").read_text()))
    assert clean.method == "json"
    assert [l.category for l in clean.lines] == ["room", "doctor_fee", "investigation", "medicine"]
    assert all(type(l.amount_paise) is int for l in clean.lines)
    assert check_arithmetic(clean.lines, clean.header.bill_total_paise).passed
    assert clean.identity.patient_name == "Ravikiran Hegde"

    messy = extract_json(json.loads((SAMPLE_BILLS / "messy_bill.json").read_text()))
    assert messy.method == "json"
    assert check_arithmetic(messy.lines, messy.header.bill_total_paise).passed
    assert messy.lines[1].description == "Misc charges"
    dup_a, dup_b = messy.lines[2], messy.lines[3]
    assert (dup_a.description, dup_a.rate_paise, dup_a.service_date) == (
        dup_b.description, dup_b.rate_paise, dup_b.service_date
    )

    assert rupees_to_paise("1,250.50") == 125_050
    assert rupees_to_paise("₹ 40") == 4_000
    assert rupees_to_paise("0.5") == 50
    with pytest.raises(ExtractionError):
        rupees_to_paise("12.345")

    assert categorise("Room Charges", None) == "room"
    assert categorise(None, "INV07") == "investigation"
    assert categorise("Something Unknown", "ZZZ99") is None

    pdf_bytes = _tiny_pdf(
        [
            "Scheme: PRIVATE",
            "Admission Date: 01/07/2026",
            "Discharge Date: 03/07/2026",
            "Grand Total: 60000",
            "Investigations",
            "1 CBC test INV01 1 40000 40000 01/07/2026",
            "2 LFT INV02 1 20000 20000 01/07/2026",
        ]
    )
    fake_unused = FakeProvider()
    pdf_bill = extract_pdf(pdf_bytes, provider=fake_unused)
    assert pdf_bill.method == "pdf"
    assert fake_unused.calls == []
    assert [l.code for l in pdf_bill.lines] == ["INV01", "INV02"]
    assert [l.category for l in pdf_bill.lines] == ["investigation", "investigation"]
    assert check_arithmetic(pdf_bill.lines, pdf_bill.header.bill_total_paise).passed

    fallback_pdf = _tiny_pdf(
        [
            "Scheme: PRIVATE",
            "Admission Date: 01/07/2026",
            "Discharge Date: 03/07/2026",
            "Grand Total: 150",
            "Patient Name: Deepika Nair",
            "Pharmacy bundle dispensed on 01/07/2026, see attached invoice for details.",
        ]
    )
    fake_llm = FakeProvider()
    fake_llm.queue(
        json.dumps(
            {
                "lines": [
                    {
                        "line_no": "1",
                        "description": "Tab X",
                        "code": None,
                        "quantity": "10",
                        "rate": "15",
                        "amount": "150",
                        "service_day": "day 1",
                        "section": "Pharmacy",
                    }
                ]
            }
        )
    )
    fallback_bill = extract_pdf(fallback_pdf, provider=fake_llm)
    assert fallback_bill.method == "llm_fallback"
    assert len(fake_llm.calls) == 1
    payload = fake_llm.calls[0]["user"]
    assert "<bill_data>" in payload
    assert "Deepika Nair" not in payload
    assert "01/07/2026" not in payload
    [f_line] = fallback_bill.lines
    assert (f_line.rate_paise, f_line.amount_paise, f_line.category) == (1_500, 15_000, "medicine")
    assert f_line.service_date == date(2026, 7, 1)
    assert check_arithmetic(fallback_bill.lines, fallback_bill.header.bill_total_paise).passed


def test_fr01_upload_creates_case(db_session, api):
    """create_case stores the case (status uploaded, then the gate runs in the same call),
    its bill lines and its identity, with an audit event for the create. A gate mismatch
    ends extraction_mismatch, with no findings run. The policies a case can be attached to
    are listed by GET /policies (metadata only). (FR-01)"""
    policy = make_policy(db_session)
    case = svc_case(
        db_session, policy,
        [line("X-ray chest", 50_000), line("CBC", 30_000, quantity=2)],
        identity={"patient_name": "Arjun Balasubramanian", "phone": "9999900001"},
    )
    assert case.status == "extracted"
    assert case.uploaded_by == "uploader-1"
    assert case.patient_ref.startswith("SYN-")
    assert len(case.bill_lines) == 2

    identity = masking.load_identity(db_session, case.id)
    assert identity.patient_name == "Arjun Balasubramanian"
    assert identity.phone == "9999900001"

    events = db_session.query(AuditEvent).filter_by(entity_type="case", entity_id=case.id).all()
    assert any(e.action == "create" for e in events)
    assert any(e.action == "status_change" for e in events)  # the gate transition

    mismatch = svc_case(db_session, policy, [line("X-ray chest", 50_000, amount_paise=60_000)])
    assert mismatch.status == "extraction_mismatch"
    assert current_findings(db_session, mismatch.id) == []

    from app.extract import BillHeader, ExtractedBill, ExtractedLine, IdentityFields

    bad_bill = ExtractedBill(
        header=BillHeader(
            scheme="PMJAY", admission_date=ADMISSION, discharge_date=ADMISSION,
            bill_total_paise=50_000, package_code=None,
        ),
        lines=[
            ExtractedLine(
                line_no=1, description="X-ray", code=None, quantity=1, rate_paise=50_000,
                amount_paise=50_000, service_date=ADMISSION, category=None,
            )
        ],
        identity=IdentityFields(),
        method="json",
    )
    with pytest.raises(services.BadRequest):  # scheme mismatch against the PRIVATE policy
        services.create_case(db_session, bad_bill, policy.id, "uploader-1")
    with pytest.raises(services.BadRequest):  # unknown policy_id
        services.create_case(db_session, bad_bill, 999_999, "uploader-1")

    r = api.get("/policies", headers=api_headers())
    assert r.status_code == 200
    listed = r.json()
    assert any(p["id"] == policy.id and p["scheme"] == "PRIVATE" for p in listed)
    assert "case_identity" not in listed[0] and "patient_name" not in listed[0]  # FR-24

    assert api.get("/policies").status_code == 401  # no API key


def test_fr03_extraction_gate_blocks_mismatch(db_session, api):
    """The extraction gate (sum of lines == bill total within 100 paise, and every line's
    quantity x rate == amount) runs before any matching or findings. On failure the case
    is extraction_mismatch and GET /cases/{id} carries the failure reasons (gate_reasons);
    on success gate_reasons is empty and the case reaches extracted with no findings run
    until analyse. (FR-03)"""
    policy = make_policy(db_session)

    ok_case = svc_case(db_session, policy, [line("X-ray chest", 50_000), line("CBC", 30_000, quantity=2)])
    assert ok_case.status == "extracted"
    r = api.get(f"/cases/{ok_case.id}", headers=api_headers())
    assert r.status_code == 200
    body = r.json()
    assert body["case"]["status"] == "extracted"
    assert body["gate_reasons"] == []
    assert body["findings"] == []  # no matching/findings run by the gate itself

    mismatch = svc_case(db_session, policy, [line("X-ray chest", 50_000, amount_paise=60_000)])
    assert mismatch.status == "extraction_mismatch"
    r = api.get(f"/cases/{mismatch.id}", headers=api_headers())
    assert r.status_code == 200
    body = r.json()
    assert body["case"]["status"] == "extraction_mismatch"
    assert body["gate_reasons"] == ["line 1: quantity x rate != amount (1 x 50000 != 60000)"]
    assert body["findings"] == []


def test_fr04_correction_logs_audit_event(db_session):
    """A correction is audited with old/new numeric values and a masked reason; from
    extraction_mismatch it only re-runs the gate; from a post-analysis state it supersedes
    every proposed finding, bumps analysis_run, and re-gates; and it is refused once a
    finding is approved. (FR-04)"""
    make_rate_table(db_session, scheme="PRIVATE", entries=[{"code": "PROC1", "amount_paise": 100_000}])
    policy = make_policy(db_session, scheme="PRIVATE")

    mismatch = svc_case(
        db_session, policy, [line("Consultation", 100_000, amount_paise=90_000)],
        bill_total_paise=100_000,  # so only the line-level check fails, not the totals check
        identity={"patient_name": "Ram Mehta", "phone": "9876543210"},
    )
    assert mismatch.status == "extraction_mismatch"
    bad_line = mismatch.bill_lines[0]

    updated, gate, correction_audit = services.correct_line(
        db_session, mismatch.id, bad_line.id, {"amount_paise": 100_000},
        reason="Fixed amount for Ram Mehta, phone 9876543210", actor_id="uploader-1",
    )
    assert gate.passed
    assert correction_audit.entity_type == "bill_line" and correction_audit.entity_id == bad_line.id
    assert mismatch.status == "extracted"
    assert updated.amount_paise == 100_000
    assert updated.corrected is True
    assert updated.corrected_at is not None

    audit = (
        db_session.query(AuditEvent)
        .filter_by(entity_type="bill_line", entity_id=bad_line.id, action="correct")
        .one()
    )
    old_value, new_value = json.loads(audit.old_value), json.loads(audit.new_value)
    assert old_value == {"amount_paise": 90_000}
    assert new_value["amount_paise"] == 100_000
    assert "Ram" not in new_value["reason"] and "9876543210" not in new_value["reason"]
    assert masking.scan(audit.old_value, None) == [] and masking.scan(audit.new_value, None) == []

    case = svc_case(db_session, policy, [line("Consultation", 150_000, code="PROC1")])
    case = analyse_success(db_session, case)
    assert case.status == "analysed"
    assert case.analysis_run == 1
    [finding] = current_findings(db_session, case.id)
    finding_id = finding.id

    corrected_line, gate2, _correction_audit2 = services.correct_line(
        db_session, case.id, case.bill_lines[0].id, {"rate_paise": 160_000},
        reason="corrected rate", actor_id="uploader-1",
    )
    assert case.analysis_run == 2
    superseded = db_session.get(Finding, finding_id)
    assert superseded.status == "superseded"
    assert case.status in ("extracted", "extraction_mismatch")

    # approving a finding, then correcting, is refused
    case2 = svc_case(db_session, policy, [line("Consultation", 150_000, code="PROC1")])
    case2 = analyse_success(db_session, case2)
    [f2] = current_findings(db_session, case2.id)
    services.review_finding(db_session, f2.id, "approve", None, None, actor_id="reviewer-1")
    with pytest.raises(services.Conflict):
        services.correct_line(
            db_session, case2.id, case2.bill_lines[0].id, {"rate_paise": 170_000},
            reason="try again", actor_id="uploader-1",
        )


def test_fr17_review_edits_explanation_not_amount(db_session):
    """A reviewer may edit only a finding's explanation, never its amount; review_finding
    takes no amount parameter at all. The uploader is refused by the four-eyes rule; the
    case moves in_review -> approved when something is approved, or -> closed_no_findings
    when everything is rejected. (FR-17, §2)"""
    assert "amount" not in inspect.signature(services.review_finding).parameters
    assert "amount_paise" not in inspect.signature(services.review_finding).parameters

    make_rate_table(db_session, scheme="PRIVATE", entries=[{"code": "PROC1", "amount_paise": 100_000}])
    policy = make_policy(db_session, scheme="PRIVATE")
    case = svc_case(
        db_session, policy, [line("Consultation", 150_000, code="PROC1")],
        identity={"patient_name": "Ram Mehta"},
    )
    case = analyse_success(db_session, case)
    [finding] = current_findings(db_session, case.id)
    original_amount = finding.amount_paise

    with pytest.raises(services.Forbidden):
        services.review_finding(db_session, finding.id, "approve", None, "edited", actor_id="uploader-1")
    forbidden_audit = (
        db_session.query(AuditEvent).filter_by(action="four_eyes_denied", entity_id=case.id).all()
    )
    assert len(forbidden_audit) == 1

    finding, review = services.review_finding(
        db_session, finding.id, "approve", None, "Ram Mehta was billed above schedule.",
        actor_id="reviewer-1",
    )
    assert finding.amount_paise == original_amount
    assert "Ram" not in finding.explanation
    db_session.refresh(case)
    assert case.status == "approved"

    # a second, all-rejected case ends closed_no_findings
    case2 = svc_case(db_session, policy, [line("Consultation", 150_000, code="PROC1")])
    case2 = analyse_success(db_session, case2)
    [f2] = current_findings(db_session, case2.id)
    services.review_finding(db_session, f2.id, "reject", "not an overcharge", None, actor_id="reviewer-1")
    db_session.refresh(case2)
    assert case2.status == "closed_no_findings"


def test_fr18_rejection_reason_masked_and_recalled_in_memory(db_session):
    """A rejection reason containing PHI is masked in both `reviews` and `agent_memory`,
    keyed by finding_type:scheme; a later case sharing that scope recalls it during its
    agent run. (FR-18)"""
    make_rate_table(db_session, scheme="PRIVATE", entries=[{"code": "PROC1", "amount_paise": 100_000}])
    policy = make_policy(db_session, scheme="PRIVATE")

    case = svc_case(
        db_session, policy, [line("Consultation", 150_000, code="PROC1")],
        identity={"patient_name": "Ram Mehta", "phone": "9876543210"},
    )
    case = analyse_success(db_session, case)
    [finding] = current_findings(db_session, case.id)

    reason = "Ram Mehta (9876543210) confirmed this rate is contracted; not an overcharge."
    finding, review = services.review_finding(
        db_session, finding.id, "reject", reason, None, actor_id="reviewer-1",
    )
    assert "Ram" not in review.reason and "9876543210" not in review.reason

    memory = db_session.query(AgentMemory).filter_by(source_review_id=review.id).one()
    assert memory.scope == f"{finding.type}:PRIVATE"
    assert "Ram" not in memory.reason and "9876543210" not in memory.reason

    case2 = svc_case(db_session, policy, [line("Consultation", 150_000, code="PROC1")])
    import app.llm as llm_module

    original_backoff = llm_module.RETRY_BACKOFF_SECONDS
    llm_module.RETRY_BACKOFF_SECONDS = 0
    try:
        forced_fail = FakeProvider()
        forced_fail.time_out()
        forced_fail.time_out()
        with pytest.raises(services.Unavailable):
            services.analyse(db_session, case2.id, "uploader-1", provider=forced_fail)
        finding_ids = [f.id for f in current_findings(db_session, case2.id)]
        fake = FakeProvider()
        queue_steps(fake, recall_step(), submit_step(finding_ids))
        services.analyse(db_session, case2.id, "uploader-1", provider=fake)
    finally:
        llm_module.RETRY_BACKOFF_SECONDS = original_backoff

    payload_after_recall = fake.calls[-1]["user"]
    assert memory.reason in payload_after_recall


def test_fr20_review_queue_lists_pending_cases(db_session):
    """The review queue lists only analysed/analysis_partial (awaiting first review) and
    in_review cases. (FR-20)"""
    make_rate_table(
        db_session, scheme="PRIVATE",
        entries=[{"code": "PROC1", "amount_paise": 100_000}, {"code": "PROC2", "amount_paise": 20_000}],
    )
    policy = make_policy(db_session, scheme="PRIVATE")

    uploaded_case = svc_case(db_session, policy, [line("Consultation", 100_000, amount_paise=90_000)])
    analysed_case = analyse_success(
        db_session, svc_case(db_session, policy, [line("Consultation", 150_000, code="PROC1")])
    )
    in_review_case = analyse_success(
        db_session, svc_case(
            db_session, policy,
            [line("Consultation", 150_000, code="PROC1"), line("Follow-up", 30_000, code="PROC2")],
        )
    )
    findings = current_findings(db_session, in_review_case.id)
    assert len(findings) == 2
    services.review_finding(db_session, findings[0].id, "approve", None, None, actor_id="reviewer-1")
    db_session.refresh(in_review_case)
    assert in_review_case.status == "in_review"  # one finding still proposed

    queue_ids = {c.id for c in services.review_queue(db_session)}
    assert uploaded_case.id not in queue_ids
    assert analysed_case.id in queue_ids
    assert in_review_case.id in queue_ids


def test_fr26_admin_loads_rate_table_and_policy(db_session):
    """Admin loads a rate table (CSV) and a policy document (.md/.txt, optionally with
    limits), both usable immediately by rag and rules, and both audited. Bad input and bad
    limits are rejected with BadRequest. (FR-26, FR-28)"""
    csv_text = "code,name,amount_paise,inclusions\nINV01,CBC,40000,\nPKG-A,Package A,300000,ward|nursing\n"
    table, count = services.load_rate_table_csv(
        db_session, csv_text, "PRIVATE", date(2026, 1, 1), None, "synthetic_private.csv", "admin-1",
    )
    assert count == 2
    assert lookup_rate(db_session, "PRIVATE", "INV01", date(2026, 6, 1)).amount_paise == 40_000

    policy_text = (
        "# SYNTHETIC Room Policy\n\n"
        "## Room rent\nRoom rent cap: room rent is payable up to the eligible daily limit.\n"
    )
    limits = {"sum_insured_paise": 50_000_000, "room_rent_cap_per_day_paise": 500_000, "copay_percent": 0}
    policy, chunk_count = services.load_policy_document(
        db_session, policy_text, "PRIVATE", date(2026, 1, 1), None, "room_policy.md", "admin-1",
        limits=limits,
    )
    assert chunk_count >= 1
    assert search_policy(db_session, policy.id, "PRIVATE", date(2026, 6, 1), "room rent cap")

    rate_audit = db_session.query(AuditEvent).filter_by(entity_type="rate_table", entity_id=table.id).one()
    policy_audit = db_session.query(AuditEvent).filter_by(entity_type="policy", entity_id=policy.id).one()
    assert json.loads(rate_audit.new_value)["entry_count"] == 2
    assert json.loads(policy_audit.new_value)["has_limits"] is True

    case = svc_case(db_session, policy, [line("Private room", 650_000, quantity=2, category="room")])
    [breach] = of_type(run_all_rules(db_session, case.id), "room_rent_cap_breach")
    assert breach.amount_paise == 300_000

    with pytest.raises(services.BadRequest):
        services.load_rate_table_csv(
            db_session, "not,a,valid,header\n1,2,3,4\n", "PRIVATE", date(2026, 1, 1), None,
            "bad.csv", "admin-1",
        )

    base_limits = {"sum_insured_paise": 1, "copay_percent": 0}
    bad_limits_cases = [
        {**base_limits, "room_rent_cap_per_day_paise": 1, "room_rent_cap_percent_of_si": 1},  # both
        {**base_limits},  # neither
        {**base_limits, "room_rent_cap_per_day_paise": 1.5},  # float
        {**base_limits, "room_rent_cap_per_day_paise": -1},  # negative
        {**base_limits, "room_rent_cap_per_day_paise": 1, "unknown_key": 1},  # unknown key
    ]
    for bad_limits in bad_limits_cases:
        with pytest.raises(services.BadRequest):
            services.load_policy_document(
                db_session, policy_text, "PRIVATE", date(2026, 1, 1), None, "room_policy.md",
                "admin-1", limits=bad_limits,
            )


def test_fr27_every_finding_has_citation_and_traceable_amount(db_session):
    """Every finding of a rich, agent-narrated case has a non-null citation document,
    section and version, plus either a chunk or a rate_entry_id, and every non-null amount
    references a bill_line_id or rate_entry_id. A raw insert with neither id set violates
    the schema-level CHECK. (FR-27)"""
    make_rate_table(
        db_session,
        entries=[
            {"code": "PKG-CHOLE", "amount_paise": 3_000_000, "inclusions": ["ward", "nursing"]},
            {"code": "NUR01", "amount_paise": 40_000},
        ],
    )
    policy = make_policy(
        db_session,
        "# SYNTHETIC Exclusions\n\n## Exclusions\nSpectacles are excluded from cover.\n",
        limits={"room_rent_cap_per_day_paise": 500_000},
    )
    case = svc_case(
        db_session, policy,
        [
            line("Laparoscopic cholecystectomy", 2_950_000, code="PKG-CHOLE", category="ot"),
            line("Nursing care", 50_000, quantity=2, code="NUR01"),
            line("Private room", 600_000, quantity=2, category="room"),
            line("Spectacles frame", 250_000),
            line("Misc charges", 5_000),
        ],
    )
    case = analyse_success(db_session, case)

    findings = current_findings(db_session, case.id)
    assert findings
    for f in findings:
        assert f.citation_document and f.citation_section and f.citation_version
        assert f.citation_chunk is not None or f.rate_entry_id is not None
        if f.amount_paise is not None:
            assert f.bill_line_id is not None or f.rate_entry_id is not None

    with pytest.raises(IntegrityError):
        db_session.add(
            Finding(
                case_id=case.id, analysis_run=case.analysis_run, bill_line_id=None, rate_entry_id=None,
                type="not_checked", confidence="needs_review", citation_document="x",
                citation_section="x", citation_version="x",
            )
        )
        db_session.flush()
    db_session.rollback()


def test_fr28_audit_event_on_every_state_change(db_session):
    """A full journey (upload -> analyse -> review all -> letter) leaves a PHI-free audit
    event for every case transition, every finding create and status change, the review
    and the letter; AuditEvent exposes no update/delete path. (FR-28)"""
    make_rate_table(db_session, scheme="PRIVATE", entries=[{"code": "PROC1", "amount_paise": 100_000}])
    policy = make_policy(db_session, scheme="PRIVATE")
    case = svc_case(
        db_session, policy, [line("Consultation", 150_000, code="PROC1")],
        identity={"patient_name": "Ram Mehta", "phone": "9876543210"},
    )
    case = analyse_success(db_session, case)
    [finding] = current_findings(db_session, case.id)
    finding, review = services.review_finding(
        db_session, finding.id, "approve", None, None, actor_id="reviewer-1",
    )
    db_session.refresh(case)
    assert case.status == "approved"
    letter = services.generate_letter(db_session, case.id, "reviewer-1")

    events = db_session.query(AuditEvent).all()
    case_events = [e for e in events if e.entity_type == "case" and e.entity_id == case.id]
    assert {json.loads(e.new_value).get("status") for e in case_events if e.action == "status_change"} >= {
        "extracted", "analysed", "in_review", "approved", "letter_ready",
    }
    finding_events = [e for e in events if e.entity_type == "finding" and e.entity_id == finding.id]
    assert any(e.action == "create" for e in finding_events)
    assert any(e.action == "status_change" for e in finding_events)
    assert any(e.entity_type == "review" and e.entity_id == review.id for e in events)
    assert any(e.entity_type == "letter" and e.entity_id == letter.id for e in events)

    for e in events:
        for value in (e.old_value, e.new_value):
            if value is not None:
                assert masking.scan(value, None) == []
                assert "Ram" not in value and "9876543210" not in value

    assert not hasattr(services, "update_audit")
    assert not hasattr(services, "delete_audit")


def test_fr29_invalid_transition_returns_409(db_session, api):
    """Every disallowed case/finding transition is rejected with Conflict (mapped to 409
    at the HTTP layer). (FR-29)"""
    make_rate_table(db_session, scheme="PRIVATE", entries=[{"code": "PROC1", "amount_paise": 100_000}])
    policy = make_policy(db_session, scheme="PRIVATE")

    mismatch = svc_case(db_session, policy, [line("Consultation", 100_000, amount_paise=90_000)])
    with pytest.raises(services.Conflict):
        services.analyse(db_session, mismatch.id, "uploader-1")

    case = svc_case(db_session, policy, [line("Consultation", 150_000, code="PROC1")])
    case = analyse_success(db_session, case)
    [finding] = current_findings(db_session, case.id)
    services.review_finding(db_session, finding.id, "approve", None, None, actor_id="reviewer-1")

    with pytest.raises(services.Conflict):  # already approved
        services.review_finding(db_session, finding.id, "approve", None, None, actor_id="reviewer-1")

    superseded_case = svc_case(db_session, policy, [line("Consultation", 150_000, code="PROC1")])
    superseded_case = analyse_success(db_session, superseded_case)
    [f2] = current_findings(db_session, superseded_case.id)
    services.correct_line(
        db_session, superseded_case.id, superseded_case.bill_lines[0].id, {"rate_paise": 160_000},
        reason="fix", actor_id="uploader-1",
    )
    with pytest.raises(services.Conflict):  # superseded, not proposed
        services.review_finding(db_session, f2.id, "approve", None, None, actor_id="reviewer-1")

    db_session.refresh(case)  # approved but no letter yet
    letter_case = svc_case(db_session, policy, [line("Consultation", 150_000, code="PROC1")])
    letter_case = analyse_success(db_session, letter_case)
    with pytest.raises(services.Conflict):  # still in_review-eligible, no letter allowed
        services.generate_letter(db_session, letter_case.id, "reviewer-1")

    with pytest.raises(services.Conflict):
        services.set_case_status(db_session, case, "uploaded", "reviewer-1")  # letter_ready-bound case not yet there
    db_session.refresh(case)
    services.generate_letter(db_session, case.id, "reviewer-1")
    with pytest.raises(services.Conflict):
        services.set_case_status(db_session, case, "uploaded", "reviewer-1")  # letter_ready -> uploaded

    with pytest.raises(services.Conflict):
        services.set_finding_status(db_session, finding, "rejected", "reviewer-1")  # approved -> rejected

    # Same violations, over HTTP: every one returns 409 (FR-29, §12).
    uploader = actor_headers(api, db_session, "uploader-1", role="uploader")
    reviewer = actor_headers(api, db_session, "reviewer-1", role="reviewer")
    r = api.post(f"/cases/{mismatch.id}/analyse", headers=uploader)
    assert r.status_code == 409

    r = api.post(
        f"/findings/{finding.id}/review", headers=reviewer, json={"action": "approve"},
    )
    assert r.status_code == 409  # already approved

    r = api.post(
        f"/findings/{f2.id}/review", headers=reviewer, json={"action": "approve"},
    )
    assert r.status_code == 409  # superseded, not proposed

    r = api.post(f"/cases/{letter_case.id}/letter", headers=reviewer)
    assert r.status_code == 409  # not approved yet

    # Plus 403 (four-eyes) and 404 (unknown ids), the other §12 error codes for these routes.
    r = api.post(
        f"/findings/{f2.id}/review", headers=uploader, json={"action": "approve"},
    )
    assert r.status_code == 403

    assert api.get("/cases/999999", headers=api_headers()).status_code == 404
    assert (
        api.post("/findings/999999/review", headers=reviewer, json={"action": "approve"}).status_code
        == 404
    )
    assert api.get("/cases/999999/letter", headers=api_headers()).status_code == 404


def test_fr21_health_endpoint_no_auth(api):
    """/health reports status with no auth required, even with a wrong or missing API
    key; every other endpoint still requires one. (FR-21)"""
    r = api.get("/health")
    assert (r.status_code, r.json()) == (200, {"status": "ok"})

    r = api.get("/health", headers={"X-API-Key": "wrong-key"})
    assert (r.status_code, r.json()) == (200, {"status": "ok"})

    assert api.get("/review-queue").status_code == 401
    assert api.get("/review-queue", headers={"X-API-Key": "wrong-key"}).status_code == 401
