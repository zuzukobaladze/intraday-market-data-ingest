"""`ingest new-source`: create a source folder from the template."""

import keyword
import re
import shutil
from pathlib import Path

from ingest.devtools.fixtures import AuthoringError

TEMPLATE = Path(__file__).parent / "template"
_ID = re.compile(r"[a-z][a-z0-9_]*")
DATASET = "change_me"


def new_source(root: Path, source_id: str) -> str:
    if not _ID.fullmatch(source_id):
        raise AuthoringError(f"source id {source_id!r} must match [a-z][a-z0-9_]*")
    if keyword.iskeyword(source_id):
        raise AuthoringError(
            f"source id {source_id!r} is a Python keyword; pick another"
        )
    dest = root / source_id
    if dest.exists():
        raise AuthoringError(f"{dest} already exists")
    shutil.copytree(TEMPLATE, dest, ignore=shutil.ignore_patterns("__pycache__"))
    manifest = dest / "source.yaml"
    manifest.write_text(manifest.read_text().replace("__SOURCE_ID__", source_id))
    for sub in ("fixtures", "expected"):
        (dest / sub).mkdir()
        (dest / sub / ".gitkeep").touch()
    return (
        f"Created {dest}. Next:\n"
        f"  1. Fill in {dest}/source.yaml (replace every CHANGE-ME) and scraper.py\n"
        f"  2. ingest record {source_id} {DATASET} --date YYYY-MM-DD --name normal\n"
        "     and a day without data yet: --date <future day> --name not-published\n"
        f"  3. Write parse in scraper.py, then: ingest golden {source_id} {DATASET}\n"
        "  4. Run: make check   (it lists what is still missing)"
    )
