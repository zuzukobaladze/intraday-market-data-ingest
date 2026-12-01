"""PreToolUse hook: keep a source change inside `sources/<id>/` (and `docs/`).

Reads the hook JSON on stdin; exits 2 with a message on stderr to block the edit.

Honest limit: this guides an agent and stops accidents. It only sees the file-editing
tools; a shell command can still write any file. The gate is the CI scope job
(`ingest check-scope`), which no local setting can switch off.
"""

import json
import os
import sys
from pathlib import Path

ALLOWED = ("sources", "docs")

MESSAGE = """\
Blocked: {path} is outside the areas a source change may touch.
A source change may touch only sources/<id>/ (and docs/). Do not edit shared code,
tests, CI or config to get a check green.
If the shared contract seems wrong, stop and tell the human what you tried.
Maintainers doing shared-code work start the session with INGEST_SHARED_CHANGE=1.
"""


def main() -> int:
    if os.environ.get("INGEST_SHARED_CHANGE") == "1":
        return 0
    data = json.load(sys.stdin)
    target = (data.get("tool_input") or {}).get("file_path") or (
        data.get("tool_input") or {}
    ).get("notebook_path")
    if not target:
        return 0
    cwd = Path(data.get("cwd") or ".")
    root = Path(os.environ.get("CLAUDE_PROJECT_DIR") or cwd).resolve()
    path = (cwd / target).resolve()  # resolves symlinks and `..`
    if not path.is_relative_to(root):
        return 0
    rel = path.relative_to(root)
    if rel.parts and rel.parts[0] in ALLOWED and len(rel.parts) > 1:
        return 0
    print(MESSAGE.format(path=rel), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
