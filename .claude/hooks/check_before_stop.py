"""Stop hook: do not let the agent finish while uncommitted work fails `make check`.

Exits 0 at once when the hook is already active (`stop_hook_active`, to avoid a loop)
or the working tree has no uncommitted changes. Otherwise runs `make check`; on
failure it exits 2 with the tail of the output, which blocks the stop once per turn so
the agent sees what to fix.

Honest limit: advisory, like every local hook. Committed work is not checked here; CI
runs the same `make check`.
"""

import json
import os
import subprocess
import sys

TAIL_LINES = 40


def main() -> int:
    data = json.load(sys.stdin)
    if data.get("stop_hook_active"):
        return 0
    root = os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or "."
    status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=root, capture_output=True, text=True
    )
    if status.returncode != 0 or not status.stdout.strip():
        return 0
    check = subprocess.run(["make", "check"], cwd=root, capture_output=True, text=True)
    if check.returncode == 0:
        return 0
    tail = (check.stdout + check.stderr).splitlines()[-TAIL_LINES:]
    print(
        "`make check` fails; fix this before finishing:\n"
        + "\n".join(tail)
        + "\nIf the failure is outside your sources/<id>/ folder, do not edit shared "
        "code: stop and tell the human what failed and what you tried.",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    sys.exit(main())
