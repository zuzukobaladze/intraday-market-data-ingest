"""Path-scope check: a source change may touch only `sources/<id>/`, one source per PR.

Standard library only and no imports from `ingest`: CI runs this file directly
(`python3 src/ingest/devtools/scope.py`) from the base branch, without installing the
project and without executing any code of the pull request it judges.
Anything outside one source folder is a shared-code change and must be declared as one.
"""

import argparse
import posixpath
import re
import subprocess
import sys
from collections.abc import Sequence
from typing import Literal

SOURCE_ID = re.compile(r"[a-z][a-z0-9_]*")


class ScopeError(Exception):
    pass


def _source_id(path: str) -> str | None:
    parts = posixpath.normpath(path).split("/")
    # A file inside a folder: `sources/<id>/...`. `sources/__init__.py` is shared.
    if len(parts) >= 3 and parts[0] == "sources" and SOURCE_ID.fullmatch(parts[1]):
        return parts[1]
    return None


def sources_touched(changed: Sequence[str]) -> set[str]:
    return {i for p in changed if (i := _source_id(p))}


def out_of_scope(changed: Sequence[str]) -> list[str]:
    return [p for p in changed if _source_id(p) is None]


def classify(changed: Sequence[str]) -> Literal["source", "shared"]:
    if out_of_scope(changed) or len(sources_touched(changed)) > 1:
        return "shared"
    return "source"


def changed_paths(base: str, head: str = "HEAD") -> list[str]:
    """Paths changed on `head` since it diverged from `base` (three dots).

    `--no-renames` lists both the old and the new path of a move, so a file moved out
    of shared code into a source folder still counts as a shared change.
    """
    r = subprocess.run(
        ["git", "diff", "--name-only", "--no-renames", "-z", f"{base}...{head}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if r.returncode != 0:
        raise ScopeError(f"git could not diff {base!r}...{head!r}: {r.stderr.strip()}")
    return [p for p in r.stdout.split("\0") if p]


def local_paths() -> list[str]:
    """Uncommitted and untracked (not ignored) paths of the working tree."""
    r = subprocess.run(
        ["git", "status", "--porcelain", "-z", "--untracked-files=all", "--no-renames"],
        capture_output=True,
        text=True,
        check=False,
    )
    if r.returncode != 0:
        raise ScopeError(f"git status failed: {r.stderr.strip()}")
    # Each entry is "XY path", the path relative to the repository root.
    return [e[3:] for e in r.stdout.split("\0") if e]


def check(base: str, head: str | None, allow_shared: bool) -> int:
    """Without `head` (a local run) uncommitted and untracked work counts too."""
    changed = changed_paths(base, head or "HEAD")
    if head is None:
        changed = sorted(set(changed) | set(local_paths()))
    kind = classify(changed)
    print(f"scope: {kind} change ({len(changed)} files)")
    if kind == "source" or allow_shared:
        return 0
    outside = out_of_scope(changed)
    if outside:
        print("A source change may touch only sources/<id>/. Out of scope:")
        print("\n".join(f"  {p}" for p in outside))
    else:
        touched = ", ".join(sorted(sources_touched(changed)))
        print(f"One pull request, one source; this one touches: {touched}")
    print("If this is a deliberate shared-code change, add the pull request label")
    print("`shared-change`.")
    return 1


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="scope.py")
    p.add_argument("--base", required=True)
    p.add_argument("--head")
    p.add_argument("--allow-shared", action="store_true")
    a = p.parse_args(argv)
    try:
        return check(a.base, a.head, a.allow_shared)
    except ScopeError as e:
        print(f"scope: error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
