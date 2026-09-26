"""SEC-10 PreToolUse hook: block edits to .env, *.db, .git/ and .venv/.

Reads the Claude Code hook JSON from stdin. Exit 2 blocks the tool call and
feeds stderr back to Claude; exit 0 allows it. Standard library only.
"""

import json
import sys
from pathlib import PurePath

PROTECTED_DIRS = {".git", ".venv"}


def block_reason(file_path: str) -> str | None:
    """Return why file_path is protected under SEC-10, or None if editable."""
    parts = [p.lower() for p in PurePath(file_path.replace("\\", "/")).parts]
    if not parts:
        return None
    name = parts[-1]
    if name == ".env":
        return "secrets file .env must never be edited or committed (SEC-08, SEC-10)"
    if name.endswith(".db"):
        return "database files (*.db) must never be edited directly (SEC-10)"
    for d in PROTECTED_DIRS:
        if d in parts[:-1]:
            return f"files inside {d}/ must never be edited directly (SEC-10)"
    return None


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        # Fail closed: a guard that cannot read its input must not allow the edit.
        print("Blocked by SEC-10 guardrail: unreadable hook input.", file=sys.stderr)
        return 2
    file_path = (payload.get("tool_input") or {}).get("file_path")
    if not file_path:
        return 0
    reason = block_reason(file_path)
    if reason:
        print(f"Blocked by SEC-10 guardrail: {file_path}: {reason}.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
