"""Golden-set tests (NFR-05). Fake LLM only, offline (NFR-02). All data is SYNTHETIC.

test_nfr05_golden_set_recall_and_precision is the CI gate named in SPEC §13. The other tests
cover the labels file, the scoring function, the Wilson interval and the real-LLM runner's
refusal to run on a fake provider. None of them calls a real LLM.
"""
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import services
from app.extract import extract_json
from app.llm import FakeProvider
from evals import run_golden, scoring
from factories import analyse_success
from scripts.seed_samples import seed

import json

REPO_ROOT = Path(__file__).resolve().parent.parent
SAMPLE_BILLS = REPO_ROOT / "samples" / "bills"
LABELS = REPO_ROOT / "evals" / "golden" / "labels.json"


def _labels() -> dict:
    return scoring.load_labels(LABELS)


# ---------------------------------------------------------------- the CI gate (NFR-05)


def test_nfr05_golden_set_recall_and_precision(db_session):
    """All 10 golden bills through upload -> gate -> rules -> fake-LLM agent run; recall and
    precision (type + bill line + amount_paise) are each at least 90%. not_checked is not
    scored (FR-15). The labels are drafts: a failure here means a label or the rules need
    author review, and the message lists exactly which findings disagree. (NFR-05)"""
    labels = _labels()
    seed(db_session)
    policies = run_golden.policy_ids_by_scheme(db_session)

    scores = {}
    for entry in labels["bills"]:
        bill = extract_json(json.loads((SAMPLE_BILLS / entry["bill_file"]).read_text(encoding="utf-8")))
        case = services.create_case(db_session, bill, policies[entry["scheme"]], "uploader-1")
        assert case.status == "extracted", entry["bill_file"]
        case = analyse_success(db_session, case)
        assert case.status == "analysed", entry["bill_file"]
        scores[entry["bill_file"]] = scoring.score_bill(
            scoring.labels_to_keys(entry["expected"]), run_golden.scored_keys_for_case(db_session, case.id)
        )

    summary = scoring.aggregate(scores.values())
    disagreements = {
        name: {"missed": s.missed, "extra": s.extra} for name, s in scores.items() if not s.passed
    }
    assert summary["recall"] is not None and summary["precision"] is not None
    assert summary["recall"] >= scoring.RECALL_BAR, (summary, disagreements)
    assert summary["precision"] >= scoring.PRECISION_BAR, (summary, disagreements)


# ---------------------------------------------------------------- labels file


def test_nfr05_labels_file_loads_and_matches_schema():
    """labels.json parses with the built-in json module and passes the schema check; every
    label and bill carries the draft status marker. (NFR-05)"""
    data = _labels()
    assert scoring.validate_labels(data) == []
    assert data["status"] == "draft, needs author review"
    for bill in data["bills"]:
        assert bill["status"] == "draft, needs author review"
        for label in bill["expected"]:
            assert label["status"] == "draft, needs author review"


def test_nfr05_every_sample_bill_has_exactly_one_label():
    """samples/bills/ and labels.json list the same files; the set has the 10 bills and 20
    labelled findings SPEC NFR-05 asks for and labels every scored finding type. (NFR-05)"""
    data = _labels()
    on_disk = sorted(p.name for p in SAMPLE_BILLS.glob("*.json"))
    labelled = sorted(b["bill_file"] for b in data["bills"])
    assert on_disk == labelled
    assert len(on_disk) == 10
    assert sum(len(b["expected"]) for b in data["bills"]) == 20
    covered = {label["type"] for b in data["bills"] for label in b["expected"]}
    assert covered == set(scoring.SCORED_TYPES)


def test_nfr05_label_scheme_matches_bill_scheme():
    """Each label's scheme equals the scheme inside its bill file. (NFR-05)"""
    for entry in _labels()["bills"]:
        bill = json.loads((SAMPLE_BILLS / entry["bill_file"]).read_text(encoding="utf-8"))
        assert bill["header"]["scheme"] == entry["scheme"], entry["bill_file"]
        assert "SYNTHETIC" in bill["synthetic"]


def _valid_doc() -> dict:
    return {
        "schema_version": 1,
        "synthetic": "SYNTHETIC",
        "status": "draft, needs author review",
        "bills": [
            {
                "bill_file": "a.json", "scheme": "CGHS", "status": "draft",
                "expected": [{"type": "possible_duplicate", "line_no": 2, "amount_paise": 100, "status": "draft"}],
            }
        ],
    }


def test_nfr05_validate_labels_accepts_a_valid_document():
    assert scoring.validate_labels(_valid_doc()) == []


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d["bills"][0]["expected"][0].update(type="not_checked"),  # never scored (FR-15)
        lambda d: d["bills"][0]["expected"][0].update(type="made_up_type"),
        lambda d: d["bills"][0]["expected"][0].update(amount_paise=True),  # bool is not paise
        lambda d: d["bills"][0]["expected"][0].update(amount_paise=1.5),  # float is not paise
        lambda d: d["bills"][0]["expected"][0].update(amount_paise=-1),
        lambda d: d["bills"][0]["expected"][0].update(line_no=0),
        lambda d: d["bills"][0]["expected"][0].pop("status"),
        lambda d: d["bills"][0].update(scheme="NOPE"),
        lambda d: d["bills"][0].update(bill_file="a.txt"),
        lambda d: d["bills"].append(dict(d["bills"][0])),  # duplicate bill_file
        lambda d: d.update(schema_version=2),
        lambda d: d.pop("synthetic"),
        lambda d: d.update(bills=[]),
    ],
)
def test_nfr05_validate_labels_rejects_bad_documents(mutate):
    doc = _valid_doc()
    mutate(doc)
    assert scoring.validate_labels(doc) != []


def test_nfr05_load_labels_raises_listing_every_problem(tmp_path):
    bad = _valid_doc()
    bad["bills"][0]["scheme"] = "NOPE"
    path = tmp_path / "labels.json"
    path.write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(ValueError, match="scheme"):
        scoring.load_labels(path)


# ---------------------------------------------------------------- scoring function


def _f(type_, line_no, amount, *, with_line=True):
    bill_line = SimpleNamespace(line_no=line_no) if with_line else None
    return SimpleNamespace(type=type_, bill_line=bill_line, amount_paise=amount)


def test_nfr05_findings_to_keys_drops_not_checked_and_handles_missing_line():
    keys = scoring.findings_to_keys(
        [_f("not_checked", 1, 500), _f("rate_above_schedule", 2, 700), _f("package_overcharge", None, 9, with_line=False)]
    )
    assert keys == [("rate_above_schedule", 2, 700), ("package_overcharge", None, 9)]


def test_nfr05_score_bill_exact_match_passes():
    keys = [("rate_above_schedule", 1, 100), ("possible_duplicate", 2, 50)]
    score = scoring.score_bill(keys, list(reversed(keys)))
    assert (score.expected_count, score.actual_count, score.true_positives) == (2, 2, 2)
    assert score.passed and score.missed == [] and score.extra == []


def test_nfr05_score_bill_reports_missed_and_extra():
    expected = [("rate_above_schedule", 1, 100), ("possible_duplicate", 2, 50)]
    actual = [("rate_above_schedule", 1, 100), ("possible_duplicate", 2, 51), ("request_itemisation", 3, 10)]
    score = scoring.score_bill(expected, actual)
    assert score.true_positives == 1
    assert score.missed == [("possible_duplicate", 2, 50)]  # wrong amount is a miss
    assert score.extra == [("possible_duplicate", 2, 51), ("request_itemisation", 3, 10)]
    assert not score.passed


def test_nfr05_score_bill_counts_repeated_keys_as_a_multiset():
    key = ("rate_above_schedule", 1, 100)
    score = scoring.score_bill([key], [key, key])
    assert score.true_positives == 1 and score.extra == [key] and not score.passed


def test_nfr05_score_bill_empty_expected_and_actual_passes():
    score = scoring.score_bill([], [])
    assert score.passed and score.true_positives == 0


def test_nfr05_aggregate_recall_precision_and_bar():
    ok = scoring.score_bill([("a", 1, 1)] * 1, [("a", 1, 1)])
    bad = scoring.score_bill([("b", 1, 1)], [("c", 1, 1)])
    summary = scoring.aggregate([ok, bad])
    assert summary["bills"] == 2 and summary["bills_passed"] == 1
    assert summary["pass_rate"] == 0.5
    assert (summary["expected_findings"], summary["produced_findings"], summary["true_positives"]) == (2, 2, 1)
    assert summary["recall"] == 0.5 and summary["precision"] == 0.5
    assert summary["meets_nfr05"] is False


def test_nfr05_aggregate_bar_is_inclusive_at_ninety_percent():
    expected = [("t", i, i) for i in range(1, 21)]
    actual = expected[:18]  # 18 of 20 found, nothing extra: recall 0.9, precision 1.0
    summary = scoring.aggregate([scoring.score_bill(expected, actual)])
    assert summary["recall"] == pytest.approx(0.9) and summary["precision"] == 1.0
    assert summary["meets_nfr05"] is True
    summary = scoring.aggregate([scoring.score_bill(expected, expected[:17])])
    assert summary["meets_nfr05"] is False


def test_nfr05_aggregate_with_no_expected_findings_has_no_recall():
    summary = scoring.aggregate([scoring.score_bill([], [])])
    assert summary["recall"] is None and summary["precision"] is None
    assert summary["meets_nfr05"] is False


# ---------------------------------------------------------------- Wilson interval


def test_nfr05_wilson_interval_known_values():
    lo, hi = scoring.wilson_interval(5, 10)
    assert lo == pytest.approx(0.2366, abs=1e-3) and hi == pytest.approx(0.7634, abs=1e-3)
    lo, hi = scoring.wilson_interval(10, 10)
    assert lo == pytest.approx(0.7224, abs=1e-3) and hi == pytest.approx(1.0, abs=1e-9)
    lo, hi = scoring.wilson_interval(0, 10)
    assert lo == pytest.approx(0.0, abs=1e-9) and hi == pytest.approx(0.2776, abs=1e-3)


def test_nfr05_wilson_interval_edge_cases():
    assert scoring.wilson_interval(0, 0) == (0.0, 1.0)  # no information
    for k, n in ((-1, 5), (6, 5), (1, -1)):
        with pytest.raises(ValueError):
            scoring.wilson_interval(k, n)
    lo, hi = scoring.wilson_interval(18, 20)
    assert 0.0 <= lo < 0.9 < hi <= 1.0  # a small sample cannot rule out being under the bar


# ---------------------------------------------------------------- real-LLM runner guard


def test_nfr05_real_llm_runner_refuses_fake_provider():
    """evals/run_golden.py must refuse FakeProvider, so a fake run is never reported as a
    real evaluation. (NFR-05)"""
    with pytest.raises(run_golden.RefusedFakeProvider):
        run_golden.ensure_real_provider(FakeProvider())
    with pytest.raises(run_golden.RefusedFakeProvider):
        run_golden.run_golden(FakeProvider())
    run_golden.ensure_real_provider(object())  # anything that is not the fake passes the guard


def test_nfr05_main_with_fake_provider_exits_without_writing_results(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(run_golden.llm, "_default_provider", lambda: FakeProvider())
    monkeypatch.setattr(run_golden, "RESULTS_DIR", tmp_path / "results")
    assert run_golden.main() == 2
    assert not (tmp_path / "results").exists()
    assert "FakeProvider" in capsys.readouterr().err


def test_nfr05_write_results_is_timestamped_under_the_results_dir(tmp_path):
    path = run_golden.write_results({"summary": {}, "bills": []}, tmp_path / "results")
    assert path.parent == tmp_path / "results"
    assert path.name.startswith("golden_") and path.name.endswith("Z.json")
    assert json.loads(path.read_text(encoding="utf-8")) == {"summary": {}, "bills": []}
