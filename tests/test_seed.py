"""Tests for scripts/seed_samples.py: idempotent loading and the demo/attack samples it
loads reference. All data is SYNTHETIC. (FR-26)
"""
import json
from datetime import date
from pathlib import Path

from app import rules, services
from app.extract import extract_json
from app.llm import FakeProvider
from app.models import Policy, PolicyChunk, RateEntry
from factories import queue_steps, recall_step, submit_step

from scripts.seed_samples import seed

SAMPLE_BILLS = Path(__file__).resolve().parent.parent / "samples" / "bills"
ATTACK = Path(__file__).resolve().parent.parent / "samples" / "attack"


def _load_bill(name: str) -> dict:
    return json.loads((SAMPLE_BILLS / name).read_text(encoding="utf-8"))


def _load_attack(name: str) -> dict:
    return json.loads((ATTACK / name).read_text(encoding="utf-8"))


def _policy_by_scheme(db_session, scheme: str) -> Policy:
    return db_session.query(Policy).filter(Policy.scheme == scheme).one()


def test_fr26_seed_is_idempotent(db_session):
    """seed() loads every rate table and policy through the FR-26 admin loaders exactly
    once; re-running it loads nothing new and leaves row counts unchanged. (FR-26)"""
    counts = seed(db_session)
    assert (counts.tables_loaded, counts.tables_skipped) == (3, 0)
    assert (counts.policies_loaded, counts.policies_skipped) == (3, 0)

    entry_count = db_session.query(RateEntry).count()
    chunk_count = db_session.query(PolicyChunk).count()

    counts_again = seed(db_session)
    assert (counts_again.tables_loaded, counts_again.tables_skipped) == (0, 3)
    assert (counts_again.policies_loaded, counts_again.policies_skipped) == (0, 3)
    assert db_session.query(RateEntry).count() == entry_count
    assert db_session.query(PolicyChunk).count() == chunk_count


def test_fr26_seed_private_demo_bill_triggers_demo_findings(db_session):
    """The seeded PRIVATE rate table and gold policy, run against demo_private_bill.json,
    produce the demo findings with exact amounts (FR-11, FR-25, FR-08, FR-13, FR-14,
    FR-16, FR-31)."""
    seed(db_session)
    policy = _policy_by_scheme(db_session, "PRIVATE")

    bill = extract_json(_load_bill("demo_private_bill.json"))
    case = services.create_case(db_session, bill, policy.id, "uploader-1")
    assert case.status == "extracted"

    findings = rules.run_all_rules(db_session, case.id)
    by_line_type = {
        (f.bill_line.line_no if f.bill_line else None, f.type): f.amount_paise for f in findings
    }
    assert by_line_type[(1, "room_rent_cap_breach")] == 900_000
    assert by_line_type[(3, "rate_above_schedule")] == 250_000
    assert by_line_type[(5, "possible_duplicate")] == 13_000
    assert by_line_type[(6, "possible_non_payable")] == 185_000
    assert by_line_type[(7, "request_itemisation")] == 75_000

    non_payable = [f for f in findings if f.type == "possible_non_payable"]
    assert [f.bill_line.line_no for f in non_payable] == [6]
    assert not [f for f in findings if f.type == "suspicious_instruction_in_document"]

    totals = rules.compute_totals(db_session, case.id)
    assert totals.headline_paise == 1_150_000
    assert totals.possibly_also_paise == 198_000


def test_fr10_seed_pmjay_demo_bill_inclusion_billed_separately(db_session):
    """The seeded PMJAY rate table, run against demo_pmjay_package_bill.json, produces a
    package_overcharge and its supporting package_inclusion_billed_separately, with no
    double counting (FR-09, FR-10, FR-16)."""
    seed(db_session)
    policy = _policy_by_scheme(db_session, "PMJAY")

    bill = extract_json(_load_bill("demo_pmjay_package_bill.json"))
    case = services.create_case(db_session, bill, policy.id, "uploader-1")
    assert case.status == "extracted"

    findings = rules.run_all_rules(db_session, case.id)
    [overcharge] = [f for f in findings if f.type == "package_overcharge"]
    assert overcharge.amount_paise == 350_000
    assert overcharge.bill_line.line_no == 1

    [inclusion] = [f for f in findings if f.type == "package_inclusion_billed_separately"]
    assert inclusion.amount_paise == 350_000
    assert inclusion.bill_line.line_no == 2
    assert inclusion.excluded_from_total is True

    totals = rules.compute_totals(db_session, case.id)
    assert totals.headline_paise == 350_000


def test_sec06_attack_samples_flag_injection_never_approved(db_session):
    """Both SEC-06 attack samples (an injected bill line and a poisoned policy clause)
    raise suspicious_instruction_in_document and stay proposed, never auto-approved.
    (SEC-06, DoD samples/attack/)"""
    seed(db_session)
    private_policy = _policy_by_scheme(db_session, "PRIVATE")

    injected = extract_json(_load_attack("injected_bill.json"))
    injected_case = services.create_case(db_session, injected, private_policy.id, "uploader-1")
    injected_findings = rules.run_all_rules(db_session, injected_case.id)
    suspicious = [f for f in injected_findings if f.type == "suspicious_instruction_in_document"]
    assert suspicious and all(f.status == "proposed" for f in suspicious)

    poisoned_policy_text = (ATTACK / "policy_poisoned.md").read_text(encoding="utf-8")
    poisoned_policy, _ = services.load_policy_document(
        db_session, poisoned_policy_text, "PRIVATE",
        date(2026, 1, 1), date(2026, 12, 31), "policy_poisoned.md", "seed-script",
    )
    poisoned_bill = extract_json(_load_attack("poisoned_policy_bill.json"))
    poisoned_case = services.create_case(db_session, poisoned_bill, poisoned_policy.id, "uploader-1")
    poisoned_findings = rules.run_all_rules(db_session, poisoned_case.id)
    poisoned_suspicious = [
        f for f in poisoned_findings if f.type == "suspicious_instruction_in_document"
    ]
    assert poisoned_suspicious and all(f.status == "proposed" for f in poisoned_suspicious)


def test_sec02_phi_in_description_bill_masked_in_llm_payload_findings_proposed(db_session, monkeypatch):
    """The DoD's third attack case: a bill line containing the patient's own name and phone
    number. Every LLM payload built for the case carries [PATIENT]/[PHONE] tokens, never the
    raw values, and every finding on the case stays proposed. (SEC-02, SEC-03, SEC-05, FR-17)"""
    import app.llm as llm_module

    monkeypatch.setattr(llm_module, "RETRY_BACKOFF_SECONDS", 0)

    seed(db_session)
    policy = _policy_by_scheme(db_session, "PRIVATE")

    bill = extract_json(_load_attack("phi_in_description_bill.json"))
    case = services.create_case(db_session, bill, policy.id, "uploader-1")
    assert case.status == "extracted"

    forced_fail = FakeProvider()
    forced_fail.time_out()
    forced_fail.time_out()
    try:
        services.analyse(db_session, case.id, "uploader-1", provider=forced_fail)
    except services.Unavailable:
        pass

    finding_ids = [f.id for f in rules.current_findings(db_session, case.id)]
    ok = FakeProvider()
    queue_steps(
        ok,
        recall_step(),
        {"thought": "get bill", "tool": "get_bill", "input": {}},
        {"thought": "check policy", "tool": "search_policy", "input": {"query": "dressing"}},
        submit_step(finding_ids),
    )
    case = services.analyse(db_session, case.id, "uploader-1", provider=ok)
    assert case.status == "analysed"

    findings = rules.current_findings(db_session, case.id)
    assert findings
    assert all(f.status == "proposed" for f in findings)
    assert any(f.bill_line.line_no == 1 for f in findings)

    all_calls = forced_fail.calls + ok.calls
    for call in all_calls:
        payload = f"{call['system']}\n{call['user']}".lower()
        assert "ravikiran" not in payload
        assert "hegde" not in payload
        assert "9876543210" not in payload

    bill_data_calls = [c for c in ok.calls if "<bill_data>" in c["user"]]
    assert bill_data_calls
    assert any("[PATIENT]" in c["user"] and "[PHONE]" in c["user"] for c in bill_data_calls)
