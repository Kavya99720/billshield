"""Golden-set evaluation against the REAL LLM. (NFR-05)

Runs every bill in samples/bills/ through the real pipeline (upload -> extraction gate ->
rules.py -> agent narration with the real provider) in a throwaway SQLite database, then
scores the scored findings against evals/golden/labels.json and writes a timestamped JSON
result to evals/results/.

    python evals/run_golden.py        (or: python -m evals.run_golden)

It refuses to run with FakeProvider, so a fake run can never be mistaken for a real one.
It never touches billshield.db, never reads or prints secrets, and records only finding
types, line numbers, amounts and counts. All data is SYNTHETIC. The CI-gating twin of this
check (fake LLM, offline) is tests/test_golden.py::test_nfr05_golden_set_recall_and_precision.

Layering (NFR-07): imports app.llm, app.rules, app.services, app.extract, app.db and
app.models; never app.routes.
"""
from __future__ import annotations

import json
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:  # allow `python evals/run_golden.py` from anywhere
    sys.path.insert(0, str(REPO_ROOT))

from sqlalchemy.orm import Session, sessionmaker  # noqa: E402

from app import llm, rules, services  # noqa: E402
from app.db import init_db, make_engine  # noqa: E402
from app.extract import ExtractionError, extract_json  # noqa: E402
from app.models import Policy  # noqa: E402
from evals import scoring  # noqa: E402
from scripts.seed_samples import seed  # noqa: E402

BILLS_DIR = REPO_ROOT / "samples" / "bills"
LABELS_PATH = REPO_ROOT / "evals" / "golden" / "labels.json"
RESULTS_DIR = REPO_ROOT / "evals" / "results"
EVAL_ACTOR = "eval-runner"


class RefusedFakeProvider(Exception):
    """The runner was given FakeProvider; a golden run with it proves nothing. (NFR-05)"""


def ensure_real_provider(provider: object) -> None:
    """Refuse FakeProvider so a fake run is never mistaken for a real LLM evaluation."""
    if isinstance(provider, llm.FakeProvider):
        raise RefusedFakeProvider(
            "refusing to run: provider is FakeProvider. evals/run_golden.py measures the real "
            "LLM; the offline fake-LLM check is tests/test_golden.py."
        )


@dataclass
class BillRun:
    bill_file: str
    case_status: str
    error_code: Optional[str]
    score: scoring.BillScore


def policy_ids_by_scheme(db: Session) -> dict[str, int]:
    """The seeded policy for each scheme (scripts.seed_samples loads exactly one each)."""
    return {p.scheme: p.id for p in db.query(Policy).all()}


def scored_keys_for_case(db: Session, case_id: int) -> list[scoring.Key]:
    """Scored (type, line_no, amount_paise) keys of the case's current analysis run."""
    return scoring.findings_to_keys(rules.current_findings(db, case_id))


def run_bill(
    db: Session, bill_path: Path, expected: list[scoring.Key], policy_id: int, provider: Any
) -> BillRun:
    """Upload one bill, analyse it with `provider`, and score its findings. The rules
    findings exist even when the agent step fails (AI-02), so they are scored either way;
    `case_status`/`error_code` record whether the real agent run succeeded."""
    try:
        bill = extract_json(json.loads(bill_path.read_text(encoding="utf-8")))
    except ExtractionError as exc:
        return BillRun(bill_path.name, "not_created", f"extraction:{exc.error_code}",
                       scoring.score_bill(expected, []))
    case = services.create_case(db, bill, policy_id, EVAL_ACTOR)
    status, error = case.status, None
    if case.status == "extracted":
        try:
            case = services.analyse(db, case.id, EVAL_ACTOR, provider=provider)
            status = case.status
        except services.Unavailable as exc:
            status, error = "analysis_partial", exc.error_code
    else:
        error = "extraction_gate_failed"
    return BillRun(bill_path.name, status, error, scoring.score_bill(expected, scored_keys_for_case(db, case.id)))


def _key_json(key: scoring.Key) -> dict:
    return {"type": key[0], "line_no": key[1], "amount_paise": key[2]}


def run_golden(provider: Any, bills_dir: Path = BILLS_DIR, labels_path: Path = LABELS_PATH) -> dict:
    """Run the whole golden set once and return the result document (not yet written)."""
    ensure_real_provider(provider)
    labels = scoring.load_labels(labels_path)
    by_file = {b["bill_file"]: b for b in labels["bills"]}
    on_disk = {p.name for p in bills_dir.glob("*.json")}
    if set(by_file) != on_disk:
        raise ValueError(
            f"labels and bills disagree: unlabelled={sorted(on_disk - set(by_file))} "
            f"missing_files={sorted(set(by_file) - on_disk)}"
        )

    runs: list[BillRun] = []
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        engine = make_engine(f"sqlite:///{Path(tmp) / 'golden.db'}")
        try:
            init_db(engine)
            db = sessionmaker(bind=engine, autoflush=False)()
            try:
                seed(db)
                policies = policy_ids_by_scheme(db)
                for name in sorted(by_file):
                    entry = by_file[name]
                    expected = scoring.labels_to_keys(entry["expected"])
                    runs.append(run_bill(db, bills_dir / name, expected, policies[entry["scheme"]], provider))
            finally:
                db.close()
        finally:
            engine.dispose()

    summary = scoring.aggregate(r.score for r in runs)
    return {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "provider": type(provider).__name__,
        "model": "see LLM_MODEL (default sonnet)",
        "labels_file": "evals/golden/labels.json",
        "labels_status": labels["status"],
        "run_count": 1,
        "agent_failures": sum(1 for r in runs if r.case_status != "analysed"),
        "bills": [
            {
                "bill_file": r.bill_file,
                "passed": r.score.passed,
                "case_status": r.case_status,
                "error_code": r.error_code,
                "expected_count": r.score.expected_count,
                "produced_count": r.score.actual_count,
                "true_positives": r.score.true_positives,
                "missed": [_key_json(k) for k in r.score.missed],
                "extra": [_key_json(k) for k in r.score.extra],
            }
            for r in runs
        ],
        "summary": summary,
    }


def write_results(result: dict, results_dir: Path = RESULTS_DIR) -> Path:
    """Write the result under a UTC timestamp; never overwrites an earlier run."""
    results_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = results_dir / f"golden_{stamp}.json"
    with path.open("x", encoding="utf-8") as handle:
        json.dump(result, handle, indent=2)
        handle.write("\n")
    return path


def _pct(value: Optional[float]) -> str:
    return "n/a" if value is None else f"{value * 100:.1f}%"


def _ci(interval: list[float]) -> str:
    return f"[{interval[0] * 100:.1f}%, {interval[1] * 100:.1f}%]"


def print_report(result: dict) -> None:
    for bill in result["bills"]:
        mark = "PASS" if bill["passed"] else "FAIL"
        extra = f" (case {bill['case_status']}" + (f", {bill['error_code']}" if bill["error_code"] else "") + ")"
        print(f"{mark}  {bill['bill_file']}{extra}")
        for key in bill["missed"]:
            print(f"      missed: {key}")
        for key in bill["extra"]:
            print(f"      extra:  {key}")
    s = result["summary"]
    print()
    print(f"bills passed (exact match): {s['bills_passed']}/{s['bills']} = {_pct(s['pass_rate'])}"
          f"  Wilson 95% {_ci(s['pass_rate_wilson95'])}")
    print(f"recall:    {s['true_positives']}/{s['expected_findings']} = {_pct(s['recall'])}"
          f"  Wilson 95% {_ci(s['recall_wilson95'])}")
    print(f"precision: {s['true_positives']}/{s['produced_findings']} = {_pct(s['precision'])}"
          f"  Wilson 95% {_ci(s['precision_wilson95'])}")
    print(f"NFR-05 bar (recall >= 90% and precision >= 90%): {'met' if s['meets_nfr05'] else 'NOT met'}")
    print(f"agent runs that did not reach 'analysed': {result['agent_failures']}")
    print(f"labels status: {result['labels_status']}")


def main() -> int:
    provider = llm._default_provider()
    try:
        ensure_real_provider(provider)
    except RefusedFakeProvider as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if isinstance(provider, llm.ClaudeCliProvider):
        try:
            llm.resolve_claude_bin()
        except llm.ClaudeBinaryNotFound as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    try:
        result = run_golden(provider)
    except (ValueError, RefusedFakeProvider) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    path = write_results(result)
    print_report(result)
    print(f"\nresults written to {path.relative_to(REPO_ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
