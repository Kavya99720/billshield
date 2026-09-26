"""SEC-10 Stop hook: refuse to end the turn while the test suite is red.

No test files yet -> exit 0. Red suite -> exit 2 so Claude keeps working.
Standard library only; reuses the test run from run_tests.py.
"""

import json
import sys

from run_tests import NO_TESTS_COLLECTED, has_tests, run_pytest


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        payload = {}
    # Already continuing because of this hook: let the turn end rather than loop forever.
    if payload.get("stop_hook_active"):
        return 0
    if not has_tests():
        return 0
    code, _ = run_pytest()
    if code in (0, NO_TESTS_COLLECTED):
        return 0
    print("Tests failing, fix before ending the turn", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
