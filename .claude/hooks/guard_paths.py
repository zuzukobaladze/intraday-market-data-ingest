"""PreToolUse hook: keep a source change inside `sources/<id>/`.

Reads the hook JSON on stdin; exits 2 with a message on stderr to block the edit. It
mirrors the CI scope check (`src/ingest/devtools/scope.py`): only `sources/<id>/...`
is allowed, plus paths git ignores (they cannot enter a pull request), except
anything under .claude/.

Honest limits: this guides an agent and stops accidents. It only sees the file-editing
tools; a shell command can still write any file. It fails open on malformed input by
design. The gate is the scope workflow in CI, which reports on every pull request; it
blocks a merge only if the repository marks it a required status check.
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

SOURCE_ID = re.compile(r"[a-z][a-z0-9_]*")

MESSAGE = """\
Blocked: {path} is outside sources/<id>/.
A source change touches only sources/<id>/. Anything else, including docs/, makes the
pull request a shared change (label `shared-change`, and a session started with
INGEST_SHARED_CHANGE=1). Do not edit shared code, tests, CI or config to get a check
green. If the shared contract seems wrong, stop and tell the human what you tried.
"""


def is_ignored(root: Path, path: Path) -> bool:
    try:
        r = subprocess.run(
            ["git", "-C", str(root), "check-ignore", "-q", str(path)],
            capture_output=True,
            check=False,
        )
    except OSError:  # git unavailable: treat as not ignored
        return False
    return r.returncode == 0


def main() -> int:
    if os.environ.get("INGEST_SHARED_CHANGE") == "1":
        return 0
    try:
        data = json.load(sys.stdin)
        tool_input = data.get("tool_input") or {}
        target = tool_input.get("file_path") or tool_input.get("notebook_path")
        cwd = Path(data.get("cwd") or ".")
    except (ValueError, AttributeError):
        return 0
    if not target:
        return 0
    root = Path(os.environ.get("CLAUDE_PROJECT_DIR") or cwd).resolve()
    path = (cwd / target).resolve()  # resolves symlinks and `..`
    if not path.is_relative_to(root):
        return 0
    rel = path.relative_to(root)
    if (
        len(rel.parts) >= 3
        and rel.parts[0] == "sources"
        and SOURCE_ID.fullmatch(rel.parts[1])
    ):
        return 0
    # Never under .claude/: settings.local.json is often git-ignored and holds the
    # override.
    if rel.parts and rel.parts[0].casefold() != ".claude" and is_ignored(root, path):
        return 0
    print(MESSAGE.format(path=rel), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
