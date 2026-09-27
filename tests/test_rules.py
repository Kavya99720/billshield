"""Unit tests for app/rules.py beyond the SPEC §13 IDs (FR-16, FR-19, FR-27). All data is SYNTHETIC.

The reserved §13 tests live in tests/test_functional.py and tests/test_security.py.
"""
from pathlib import Path

from app.rules import RULE_TEXT, compute_totals, letter_total, run_all_rules
from factories import line, line_id, make_case, make_policy, make_rate_table, of_type

SPEC = Path(__file__).resolve().parent.parent / "docs" / "SPEC.md"

MIXED_POLICY = """# SYNTHETIC Mixed Policy

## Exclusions
Spectacles are excluded from cover.

## Room rent
Room rent cap applies per day.
"""


def _mixed_case(db_session):
    make_rate_table(
        db_session,
        entries=[
            {"code": "PKG-CHOLE", "amount_paise": 3_000_000, "inclusions": ["nursing"]},
            {"code": "INV01", "amount_paise": 40_000},
        ],
    )
    policy = make_policy(db_session, MIXED_POLICY, limits={"room_rent_cap_per_day_paise": 500_000})
    return make_case(
        db_session,
        policy,
        [
            line("Laparoscopic cholecystectomy", 3_100_000, code="PKG-CHOLE", category="ot"),
            line("Nursing care", 50_000, quantity=2),
            line("CBC", 45_000, code="INV01"),
            line("Private room", 600_000, category="room"),
            line("Spectacles frame", 250_000),
            line("Misc charges", 5_000),
            line("Diet consultation", 30_000),
            line("Diet consultation", 30_000),
        ],
    )


def test_rules_findings_carry_citation_and_line_or_rate(db_session):
    findings = run_all_rules(db_session, _mixed_case(db_session).id)

    assert {f.type for f in findings} >= {
        "package_overcharge", "package_inclusion_billed_separately", "rate_above_schedule",
        "room_rent_cap_breach", "possible_non_payable", "request_itemisation",
        "possible_duplicate", "not_checked",
    }
    for f in findings:
        assert f.citation_document and f.citation_section and f.citation_version
        assert f.bill_line_id is not None or f.rate_entry_id is not None
        if f.type != "package_match_needs_review":
            assert f.citation_chunk or f.rate_entry_id
        if f.amount_paise is not None:
            assert isinstance(f.amount_paise, int)


def test_rule_citation_text_is_verbatim_in_spec():
    spec = SPEC.read_text(encoding="utf-8")
    for rule_id, sentence in RULE_TEXT.items():
        assert sentence in spec, rule_id


def test_letter_total_counts_only_approved_headline_and_possibly_also(db_session):
    case = _mixed_case(db_session)
    findings = run_all_rules(db_session, case.id)

    for f in findings:
        f.status = "approved"
    db_session.flush()

    [pkg] = of_type(findings, "package_overcharge")
    superseded_rate, rate = of_type(findings, "rate_above_schedule")
    assert (superseded_rate.amount_paise, superseded_rate.excluded_from_total) == (100_000, True)
    assert rate.excluded_from_total is False
    [room] = of_type(findings, "room_rent_cap_breach")
    [npay] = of_type(findings, "possible_non_payable")
    [dup] = of_type(findings, "possible_duplicate")
    assert (pkg.amount_paise, rate.amount_paise, room.amount_paise) == (200_000, 5_000, 100_000)
    assert (npay.amount_paise, dup.amount_paise) == (250_000, 30_000)

    # superseded rate, inclusion, itemisation and not_checked are approved but never summed
    assert letter_total(db_session, case.id) == 200_000 + 5_000 + 100_000 + 250_000 + 30_000

    npay.status = "rejected"
    db_session.flush()
    assert letter_total(db_session, case.id) == 335_000


def test_totals_use_current_analysis_run_only(db_session):
    case = _mixed_case(db_session)
    run_all_rules(db_session, case.id)
    assert compute_totals(db_session, case.id).headline_paise == 200_000 + 5_000 + 100_000

    case.analysis_run = 2
    db_session.flush()
    totals = compute_totals(db_session, case.id)
    assert (totals.headline_paise, totals.possibly_also_paise, totals.not_checked_count) == (0, 0, 0)
    assert letter_total(db_session, case.id) == 0


def _repeated_excluded_item_case(db_session):
    """Line 2 repeats line 1 and matches an exclusion clause, so it carries both
    possible_duplicate and possible_non_payable, neither excluded from totals."""
    policy = make_policy(db_session, MIXED_POLICY)
    return make_case(
        db_session, policy, [line("Spectacles frame", 250_000), line("Spectacles frame", 250_000)]
    )


def _approve_all(db_session, findings):
    for f in findings:
        f.status = "approved"
    db_session.flush()


def test_possibly_also_counts_each_bill_line_once(db_session):
    """A line with two possibly-also findings counts its amount once. (FR-16, SPEC §5)"""
    case = _repeated_excluded_item_case(db_session)
    findings = run_all_rules(db_session, case.id)
    second = line_id(case, 2)
    assert {f.type for f in findings if f.bill_line_id == second} >= {
        "possible_duplicate", "possible_non_payable",
    }

    assert compute_totals(db_session, case.id).possibly_also_paise == 250_000 + 250_000


def test_headline_counts_each_bill_line_once(db_session):
    """A room line over both its scheduled rate and the room-rent cap counts only its
    larger headline finding. (FR-11, FR-16, FR-25, SPEC §5)"""
    make_rate_table(db_session, entries=[{"code": "ROOM-DLX", "amount_paise": 500_000}])
    policy = make_policy(db_session, MIXED_POLICY, limits={"room_rent_cap_per_day_paise": 400_000})
    case = make_case(
        db_session, policy, [line("Deluxe room", 900_000, code="ROOM-DLX", category="room")]
    )
    findings = run_all_rules(db_session, case.id)
    [rate] = of_type(findings, "rate_above_schedule")
    [room] = of_type(findings, "room_rent_cap_breach")
    assert rate.bill_line_id == room.bill_line_id
    assert (rate.amount_paise, room.amount_paise) == (400_000, 500_000)

    assert compute_totals(db_session, case.id).headline_paise == 500_000


def test_letter_total_counts_each_bill_line_once(db_session):
    """With every counted finding approved, the letter total equals the UI's headline plus
    possibly-also total — the two can never disagree. (FR-19, FR-31, SPEC §5)"""
    case = _repeated_excluded_item_case(db_session)
    _approve_all(db_session, run_all_rules(db_session, case.id))

    totals = compute_totals(db_session, case.id)
    assert letter_total(db_session, case.id) == totals.headline_paise + totals.possibly_also_paise
    assert letter_total(db_session, case.id) == 500_000


def test_line_disputed_total_never_exceeds_line_amount(db_session):
    """Line 2 carries rate_above_schedule (250,000) and possible_duplicate (its full 950,000):
    its possibly-also share is only what exceeds its headline share, so the line never
    contributes more than its billed amount. (FR-08, FR-16, FR-19, FR-25, SPEC §5)"""
    make_rate_table(db_session, entries=[{"code": "INV-MRI", "amount_paise": 700_000}])
    policy = make_policy(db_session, MIXED_POLICY)
    case = make_case(
        db_session,
        policy,
        [line("MRI brain", 950_000, code="INV-MRI"), line("MRI brain", 950_000, code="INV-MRI")],
    )
    findings = run_all_rules(db_session, case.id)
    second = line_id(case, 2)
    assert {f.type for f in findings if f.bill_line_id == second} == {
        "rate_above_schedule", "possible_duplicate",
    }

    totals = compute_totals(db_session, case.id)
    assert totals.headline_paise == 250_000 + 250_000
    assert totals.possibly_also_paise == 950_000 - 250_000
    # line 1 contributes 250,000; line 2 contributes exactly its billed 950,000
    assert totals.headline_paise + totals.possibly_also_paise == 250_000 + 950_000

    _approve_all(db_session, findings)
    assert letter_total(db_session, case.id) == 250_000 + 950_000
