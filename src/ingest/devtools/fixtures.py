"""Fixture and golden-file layout, shared by the authoring commands and the tests.

sources/<id>/fixtures/<dataset>/<name>.raw + <name>.meta.json   a recorded response
sources/<id>/expected/<dataset>/<name>.json                     what parse must return
"""

import json
import re
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Any

from ingest.rawstore import decode_payload, encode_sidecar
from ingest.sdk import Observation, RawPayload

NAME = re.compile(r"[a-z0-9][a-z0-9_-]*")
MAX_FIXTURE_BYTES = 64 * 1024


class AuthoringError(Exception):
    """A contributor mistake; the message says what to do next."""


def check_name(name: str) -> str:
    if not NAME.fullmatch(name):
        raise AuthoringError(f"fixture name {name!r} must match [a-z0-9][a-z0-9_-]*")
    return name


def fixture_dir(source: Path, dataset: str) -> Path:
    return source / "fixtures" / dataset


def golden_path(source: Path, dataset: str, name: str) -> Path:
    return source / "expected" / dataset / f"{name}.json"


def fixture_names(source: Path, dataset: str) -> list[str]:
    return sorted(p.stem for p in fixture_dir(source, dataset).glob("*.raw"))


def read_fixture(source: Path, dataset: str, name: str) -> RawPayload:
    base = fixture_dir(source, dataset) / name
    return decode_payload(
        base.with_suffix(".raw").read_bytes(),
        base.with_suffix(".meta.json").read_bytes(),
        f"{base}.raw",
    )


def write_fixture(source: Path, dataset: str, name: str, payload: RawPayload) -> None:
    raw = fixture_dir(source, dataset) / f"{name}.raw"
    meta = raw.with_suffix(".meta.json")
    if raw.exists() or meta.exists():
        raise AuthoringError(f"{raw} already exists; pick another --name")
    raw.parent.mkdir(parents=True, exist_ok=True)
    meta.write_bytes(encode_sidecar(payload))
    raw.write_bytes(payload.content)


def _utc(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


def golden_rows(observations: Iterable[Observation]) -> list[dict[str, Any]]:
    rows = sorted(observations, key=lambda o: (o.area, o.variable, o.delivery_start))
    return [
        {
            "area": o.area,
            "variable": o.variable,
            "delivery_start": _utc(o.delivery_start),
            "value": o.value,
            "source_published_at": _utc(o.source_published_at)
            if o.source_published_at
            else None,
        }
        for o in rows
    ]


def golden_text(rows: list[dict[str, Any]]) -> str:
    return json.dumps(rows, indent=1, sort_keys=True) + "\n"
