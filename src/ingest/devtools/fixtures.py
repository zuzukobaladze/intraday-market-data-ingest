"""Fixture and golden-file layout, shared by the authoring commands and the tests.

sources/<id>/fixtures/<dataset>/<name>.raw + <name>.meta.json   a recorded response
sources/<id>/expected/<dataset>/<name>.json                     what parse must return
"""

import json
import re
from collections.abc import Iterable
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from ingest.rawstore import RawStoreError, decode_payload, encode_sidecar
from ingest.sdk import Observation, RawPayload

NAME = re.compile(r"[a-z0-9][a-z0-9_-]*")
MAX_FIXTURE_BYTES = 64 * 1024


class AuthoringError(Exception):
    """A contributor mistake; the message says what to do next."""


class FetchFailed(AuthoringError):
    """`fetch` raised while recording; reported as one line, exit code 1."""


def check_name(name: str) -> str:
    if not NAME.fullmatch(name):
        raise AuthoringError(f"fixture name {name!r} must match [a-z0-9][a-z0-9_-]*")
    return name


def fixture_dir(source: Path, dataset: str) -> Path:
    return source / "fixtures" / dataset


def golden_path(source: Path, dataset: str, name: str) -> Path:
    return source / "expected" / dataset / f"{name}.json"


def _stems(source: Path, dataset: str, pattern: str, cut: int) -> set[str]:
    return {p.name[:-cut] for p in fixture_dir(source, dataset).glob(pattern)}


def fixture_names(source: Path, dataset: str) -> list[str]:
    """Complete fixtures: those with both a .raw and a .meta.json."""
    both = _stems(source, dataset, "*.raw", 4) & _stems(
        source, dataset, "*.meta.json", 10
    )
    return sorted(both)


def incomplete_fixtures(source: Path, dataset: str) -> list[Path]:
    """Files whose .raw/.meta.json partner is missing."""
    raws = _stems(source, dataset, "*.raw", 4)
    metas = _stems(source, dataset, "*.meta.json", 10)
    base = fixture_dir(source, dataset)
    return sorted(
        [base / f"{n}.raw" for n in raws - metas]
        + [base / f"{n}.meta.json" for n in metas - raws]
    )


def recorded_date(source: Path, dataset: str, name: str) -> date | None:
    """The local day `ingest record` was asked for (stored in the sidecar)."""
    meta = json.loads((fixture_dir(source, dataset) / f"{name}.meta.json").read_text())
    value = meta.get("recorded_for")
    return date.fromisoformat(value) if value else None


def unrecorded_message(sid: str, dataset: str, name: str) -> str:
    return (
        f"sources/{sid}/{dataset}: fixture '{name}' has no recorded date (made by "
        f"hand?). Re-record it: ingest record {sid} {dataset} --date YYYY-MM-DD "
        f"--name {name}"
    )


def off_day_message(
    observations: Iterable[Observation], day: date, tz: str, where: str
) -> str | None:
    """Why `observations` are not all on the local `day`, or None if they are."""
    zone = ZoneInfo(tz)
    days = {o.delivery_start.astimezone(zone).date() for o in observations}
    if days <= {day}:
        return None
    others = ", ".join(str(d) for d in sorted(days - {day}))
    return (
        f"{where}: parse returned observations on {others}, but this fixture was "
        f"recorded for {day}. Two possible causes: the fixture was recorded for the "
        f"wrong day (re-record it with ingest record), or parse places periods on the "
        f"wrong day or drops periods (time zone or clock-change handling): build "
        f"delivery_start with period_start_utc(day, index, tz) from ingest.sdk, never "
        f"local midnight plus minutes."
    )


def read_fixture(source: Path, dataset: str, name: str) -> RawPayload:
    base = fixture_dir(source, dataset) / name
    try:
        return decode_payload(
            base.with_suffix(".raw").read_bytes(),
            base.with_suffix(".meta.json").read_bytes(),
            f"{base}.raw",
        )
    except RawStoreError as e:
        raise AuthoringError(
            f"{e}. Fixtures are never edited by hand; record it again: ingest record "
            f"{source.name} {dataset} --date YYYY-MM-DD --name {name}"
        ) from e


def write_fixture(
    source: Path, dataset: str, name: str, payload: RawPayload, day: date
) -> None:
    raw = fixture_dir(source, dataset) / f"{name}.raw"
    meta = raw.with_suffix(".meta.json")
    if raw.exists() or meta.exists():
        raise AuthoringError(f"{raw} already exists; pick another --name")
    raw.parent.mkdir(parents=True, exist_ok=True)
    sidecar = json.loads(encode_sidecar(payload))
    sidecar["recorded_for"] = day.isoformat()  # ignored when the payload is rebuilt
    meta.write_text(json.dumps(sidecar, sort_keys=True))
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
