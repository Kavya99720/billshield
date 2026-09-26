"""SEC-10 PostToolUse hook: run the test suite after every edit.

No test files yet -> exit 0 silently. Red suite -> last 30 lines of output to
stderr and exit 2 so Claude sees the failure. Standard library only.
"""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TESTS = ROOT / "tests"
TAIL_LINES = 30
NO_TESTS_COLLECTED = 5  # pytest exit code


def has_tests() -> bool:
    """True when tests/ contains at least one pytest-style test file."""
    if not TESTS.is_dir():
        return False
    return any(TESTS.rglob("test_*.py")) or any(TESTS.rglob("*_test.py"))


def run_pytest() -> tuple[int, str]:
    """Run python -m pytest -q -x from the repo root; return (code, output)."""
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-x"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    return result.returncode, result.stdout + result.stderr


def main() -> int:
    if not has_tests():
        return 0
    code, output = run_pytest()
    if code in (0, NO_TESTS_COLLECTED):
        return 0
    tail = "\n".join(output.rstrip().splitlines()[-TAIL_LINES:])
    print(f"Tests failing after edit (SEC-10):\n{tail}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
