"""Path-scope check: a source change may touch only `sources/<id>/`, one source per PR.

Run as an ordinary CI job (`ingest check-scope`) so the gate does not depend on the
hosting plan. Anything else is a shared-code change and must be declared as one.
"""

import posixpath
import subprocess
from collections.abc import Sequence
from typing import Literal

from ingest.devtools.fixtures import AuthoringError


def _source_id(path: str) -> str | None:
    parts = posixpath.normpath(path).split("/")
    # A file inside a folder: `sources/<id>/...`. `sources/__init__.py` is shared.
    return parts[1] if len(parts) >= 3 and parts[0] == "sources" else None


def sources_touched(changed: Sequence[str]) -> set[str]:
    return {i for p in changed if (i := _source_id(p))}


def out_of_scope(changed: Sequence[str]) -> list[str]:
    return [p for p in changed if _source_id(p) is None]


def classify(changed: Sequence[str]) -> Literal["source", "shared"]:
    if out_of_scope(changed) or len(sources_touched(changed)) > 1:
        return "shared"
    return "source"


def changed_paths(base: str) -> list[str]:
    """Paths changed on this branch since it diverged from `base` (three dots)."""
    r = subprocess.run(
        ["git", "diff", "--name-only", "-z", f"{base}...HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    if r.returncode != 0:
        raise AuthoringError(f"git could not diff against {base!r}: {r.stderr.strip()}")
    return [p for p in r.stdout.split("\0") if p]
