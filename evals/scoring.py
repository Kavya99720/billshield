"""Pure scoring helpers for the golden set. (NFR-05)

No database, no LLM, no network: just label validation, finding matching and Wilson
intervals, so tests/test_golden.py can exercise them with small inline examples.

A finding matches a label when (type, bill line number, amount_paise) are all equal
(SPEC NFR-05: "matching type + bill_line_id + amount_paise"; the label file uses the
bill's own `line_no`, which is stable across databases, where a `bill_line_id` is not).
`not_checked` is never scored (FR-15). Every other finding type is scored.

Layering (NFR-07): imports only app.models (constants) from app/; never routes.
"""
from __future__ import annotations

import json
import math
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional

from app.models import FINDING_TYPES, SCHEMES

SCHEMA_VERSION = 1
UNSCORED_TYPES = frozenset({"not_checked"})
SCORED_TYPES = tuple(t for t in FINDING_TYPES if t not in UNSCORED_TYPES)
RECALL_BAR = 0.90
PRECISION_BAR = 0.90
WILSON_Z_95 = 1.96

Key = tuple[str, Optional[int], Optional[int]]  # (type, line_no, amount_paise)


# ---------------------------------------------------------------- Wilson interval


def wilson_interval(successes: int, n: int, z: float = WILSON_Z_95) -> tuple[float, float]:
    """Wilson score interval for a binomial proportion (95% by default). With n == 0 there
    is no information, so the interval is the whole range (0.0, 1.0)."""
    if n < 0 or successes < 0 or successes > n:
        raise ValueError("need 0 <= successes <= n")
    if n == 0:
        return (0.0, 1.0)
    p = successes / n
    z2 = z * z
    denom = 1 + z2 / n
    centre = (p + z2 / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z2 / (4 * n * n)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


# ---------------------------------------------------------------- labels


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def validate_labels(data: Any) -> list[str]:
    """Every schema problem in a parsed labels file; an empty list means valid."""
    problems: list[str] = []
    if not isinstance(data, dict):
        return ["top level must be an object"]
    if data.get("schema_version") != SCHEMA_VERSION:
        problems.append(f"schema_version must be {SCHEMA_VERSION}")
    if not isinstance(data.get("synthetic"), str) or not data["synthetic"].strip():
        problems.append("synthetic header is required")
    if not isinstance(data.get("status"), str) or not data["status"].strip():
        problems.append("top-level status is required")
    bills = data.get("bills")
    if not isinstance(bills, list) or not bills:
        problems.append("bills must be a non-empty list")
        return problems

    seen: set[str] = set()
    for i, bill in enumerate(bills):
        where = f"bills[{i}]"
        if not isinstance(bill, dict):
            problems.append(f"{where} must be an object")
            continue
        name = bill.get("bill_file")
        if not isinstance(name, str) or not name.endswith(".json"):
            problems.append(f"{where}.bill_file must be a .json file name")
        elif name in seen:
            problems.append(f"{where}.bill_file {name!r} is listed twice")
        else:
            seen.add(name)
        if bill.get("scheme") not in SCHEMES:
            problems.append(f"{where}.scheme must be one of {SCHEMES}")
        if not isinstance(bill.get("status"), str) or not bill["status"].strip():
            problems.append(f"{where}.status is required")
        expected = bill.get("expected")
        if not isinstance(expected, list):
            problems.append(f"{where}.expected must be a list (empty if no findings are expected)")
            continue
        for j, label in enumerate(expected):
            lw = f"{where}.expected[{j}]"
            if not isinstance(label, dict):
                problems.append(f"{lw} must be an object")
                continue
            if label.get("type") not in SCORED_TYPES:
                problems.append(f"{lw}.type must be one of the scored finding types")
            line_no = label.get("line_no", "missing")
            if line_no is not None and not (_is_int(line_no) and line_no > 0):
                problems.append(f"{lw}.line_no must be a positive integer or null")
            amount = label.get("amount_paise", "missing")
            if amount is not None and not (_is_int(amount) and amount >= 0):
                problems.append(f"{lw}.amount_paise must be integer paise >= 0 or null")
            if not isinstance(label.get("status"), str) or not label["status"].strip():
                problems.append(f"{lw}.status is required")
    return problems


def load_labels(path: Path) -> dict:
    """Parse and validate a labels file (built-in json only); ValueError lists every problem."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    problems = validate_labels(data)
    if problems:
        raise ValueError("invalid labels file:\n- " + "\n- ".join(problems))
    return data


def labels_to_keys(expected: Iterable[dict]) -> list[Key]:
    return [(e["type"], e.get("line_no"), e.get("amount_paise")) for e in expected]


def findings_to_keys(findings: Iterable[Any]) -> list[Key]:
    """Scored (type, line_no, amount_paise) keys from finding-like objects (attributes
    `type`, `amount_paise`, `bill_line` with `line_no`). `not_checked` is dropped (FR-15)."""
    keys: list[Key] = []
    for f in findings:
        if f.type in UNSCORED_TYPES:
            continue
        bill_line = getattr(f, "bill_line", None)
        keys.append((f.type, bill_line.line_no if bill_line is not None else None, f.amount_paise))
    return keys


# ---------------------------------------------------------------- scoring


@dataclass(frozen=True)
class BillScore:
    expected_count: int
    actual_count: int
    true_positives: int
    missed: list[Key] = field(default_factory=list)  # expected but not produced (false negatives)
    extra: list[Key] = field(default_factory=list)  # produced but not expected (false positives)

    @property
    def passed(self) -> bool:
        """A bill passes only on an exact match: nothing missed and nothing extra."""
        return not self.missed and not self.extra


def score_bill(expected: Iterable[Key], actual: Iterable[Key]) -> BillScore:
    """Multiset comparison of expected and actual keys."""
    exp, act = Counter(expected), Counter(actual)
    matched = exp & act
    return BillScore(
        expected_count=sum(exp.values()),
        actual_count=sum(act.values()),
        true_positives=sum(matched.values()),
        missed=sorted((exp - act).elements(), key=_sort_key),
        extra=sorted((act - exp).elements(), key=_sort_key),
    )


def _sort_key(key: Key) -> tuple:
    return (key[0], key[1] if key[1] is not None else -1, key[2] if key[2] is not None else -1)


def _rate(k: int, n: int) -> Optional[float]:
    return None if n == 0 else k / n


def aggregate(scores: Iterable[BillScore]) -> dict:
    """Overall recall, precision and per-bill pass rate, each with a Wilson 95% interval.
    `meets_nfr05` is True only when both recall and precision are at least 90% (NFR-05);
    the intervals are reported alongside and never change that comparison."""
    scores = list(scores)
    expected = sum(s.expected_count for s in scores)
    actual = sum(s.actual_count for s in scores)
    tp = sum(s.true_positives for s in scores)
    passed = sum(1 for s in scores if s.passed)
    recall, precision = _rate(tp, expected), _rate(tp, actual)
    return {
        "bills": len(scores),
        "bills_passed": passed,
        "pass_rate": _rate(passed, len(scores)),
        "pass_rate_wilson95": list(wilson_interval(passed, len(scores))),
        "expected_findings": expected,
        "produced_findings": actual,
        "true_positives": tp,
        "recall": recall,
        "recall_wilson95": list(wilson_interval(tp, expected)),
        "precision": precision,
        "precision_wilson95": list(wilson_interval(tp, actual)),
        "meets_nfr05": (
            recall is not None and precision is not None
            and recall >= RECALL_BAR and precision >= PRECISION_BAR
        ),
    }
