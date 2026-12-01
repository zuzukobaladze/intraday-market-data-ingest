"""The contract every source dataset must meet. Each check raises AssertionError whose
message tells the contributor the next command to run. test_sources.py runs them for
every source; test_devtools.py runs them against scaffolded sources."""

import json
from datetime import date, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from ingest.devtools.fixtures import (
    MAX_FIXTURE_BYTES,
    fixture_dir,
    fixture_names,
    golden_path,
    golden_rows,
    read_fixture,
)
from ingest.manifest import load_manifest
from ingest.registry import LoadedSource, discover
from ingest.sdk import Observation, RawPayload, periods_in_day
from ingest.validate import ValidationFailed, validate

PLACEHOLDER = "CHANGE-ME"
ROOT = Path(__file__).resolve().parents[2] / "sources"


def discover_all() -> tuple[dict[str, LoadedSource], str | None]:
    """Every source in the repository, or the reason none could be loaded."""
    try:
        return discover(ROOT), None
    except Exception as e:
        return {}, f"{type(e).__name__}: {e}"


def _payloads(src: LoadedSource, ds: str) -> list[tuple[str, RawPayload]]:
    return [(n, read_fixture(src.path, ds, n)) for n in fixture_names(src.path, ds)]


def _parse(src: LoadedSource, ds: str, payload: RawPayload) -> list[Observation]:
    return list(src.datasets[ds].parse(payload))


def _golden(src: LoadedSource, ds: str, name: str) -> list[object]:
    path = golden_path(src.path, ds, name)
    assert path.is_file(), (
        f"{src.manifest.id}/{ds}: fixture '{name}' has no golden file. "
        f"Run: ingest golden {src.manifest.id} {ds} --name {name}"
    )
    loaded: list[object] = json.loads(path.read_text())
    return loaded


def manifest_loads(src: LoadedSource, ds: str) -> None:
    load_manifest(src.path / "source.yaml")  # raises ManifestError with the reason
    assert ds in src.manifest.datasets and ds in src.datasets


def manifest_has_no_placeholders(src: LoadedSource, ds: str) -> None:
    text = json.dumps(src.manifest.model_dump(mode="json"))
    assert PLACEHOLDER not in text, (
        f"sources/{src.manifest.id}/source.yaml still contains {PLACEHOLDER}. "
        "Replace every placeholder (owner, description, terms, http) with real values."
    )


def dataset_has_fixture(src: LoadedSource, ds: str) -> None:
    sid = src.manifest.id
    assert fixture_names(src.path, ds), (
        f"sources/{sid}: dataset '{ds}' has no fixture. "
        f"Run: ingest record {sid} {ds} --date YYYY-MM-DD --name normal"
    )


def fixture_within_size_limit(src: LoadedSource, ds: str) -> None:
    for raw in fixture_dir(src.path, ds).glob("*.raw"):
        size = raw.stat().st_size
        assert size <= MAX_FIXTURE_BYTES, (
            f"{raw} is {size} bytes, over the {MAX_FIXTURE_BYTES} byte limit. "
            f"Delete it and record a narrower request: "
            f"ingest record {src.manifest.id} {ds} "
            f"--date YYYY-MM-DD --name {raw.stem}"
        )


def parse_matches_golden(src: LoadedSource, ds: str) -> None:
    sid = src.manifest.id
    for name, payload in _payloads(src, ds):
        expected = _golden(src, ds, name)
        actual = json.loads(json.dumps(golden_rows(_parse(src, ds, payload))))
        assert actual == expected, (
            f"sources/{sid}/{ds}: parse output for fixture '{name}' differs from "
            f"{golden_path(src.path, ds, name)}. If the parser is right and the "
            f"change is intended, run: ingest golden {sid} {ds} --name {name} "
            "and review the diff; otherwise fix parse in scraper.py."
        )


def parse_is_deterministic(src: LoadedSource, ds: str) -> None:
    for name, payload in _payloads(src, ds):
        assert _parse(src, ds, payload) == _parse(src, ds, payload), (
            f"sources/{src.manifest.id}/{ds}: parse gave different results for "
            f"fixture '{name}' on two calls. parse must be pure: no clock, no "
            "randomness, no state kept between calls, no set or dict ordering."
        )


def parsed_output_validates(src: LoadedSource, ds: str) -> None:
    spec = src.manifest.datasets[ds]
    for name, payload in _payloads(src, ds):
        try:
            validate(_parse(src, ds, payload), spec)
        except ValidationFailed as e:
            raise AssertionError(
                f"sources/{src.manifest.id}/{ds}: fixture '{name}' fails validation: "
                + "; ".join(e.reasons[:5])
                + ". Fix parse, or the series (area, variable, resolution, min, max) "
                f"in sources/{src.manifest.id}/source.yaml."
            ) from e


def _local_days(src: LoadedSource, ds: str, payload: RawPayload) -> set[date]:
    zone = ZoneInfo(src.manifest.datasets[ds].timezone)
    return {o.delivery_start.astimezone(zone).date() for o in _parse(src, ds, payload)}


def fixture_covers_at_most_one_delivery_day(src: LoadedSource, ds: str) -> None:
    for name, payload in _payloads(src, ds):
        days = sorted(map(str, _local_days(src, ds, payload)))
        assert len(days) <= 1, (
            f"sources/{src.manifest.id}/{ds}: fixture '{name}' covers {len(days)} "
            f"local days ({days[0]} to {days[-1]}). Record one day only: "
            f"ingest record {src.manifest.id} {ds} --date YYYY-MM-DD --name {name}"
        )


def some_fixture_yields_observations(src: LoadedSource, ds: str) -> None:
    sid = src.manifest.id
    names = fixture_names(src.path, ds)
    assert any(_golden(src, ds, n) for n in names), (
        f"sources/{sid}: every fixture of dataset '{ds}' parses to nothing. Record a "
        f"day that has data: ingest record {sid} {ds} --date YYYY-MM-DD --name normal"
    )


def every_golden_has_a_fixture_and_vice_versa(src: LoadedSource, ds: str) -> None:
    sid = src.manifest.id
    fixtures = set(fixture_names(src.path, ds))
    goldens = {p.stem for p in golden_path(src.path, ds, "x").parent.glob("*.json")}
    for n in sorted(fixtures - goldens):
        raise AssertionError(
            f"sources/{sid}/{ds}: fixture '{n}' has no golden. "
            f"Run: ingest golden {sid} {ds} --name {n}"
        )
    for n in sorted(goldens - fixtures):
        raise AssertionError(
            f"sources/{sid}/{ds}: golden '{n}.json' has no fixture. Delete "
            f"{golden_path(src.path, ds, n)} or record it: "
            f"ingest record {sid} {ds} --date YYYY-MM-DD --name {n}"
        )


def period_indexed_dataset_has_clock_change_fixture(src: LoadedSource, ds: str) -> None:
    spec = src.manifest.datasets[ds]
    if not spec.period_indexed:
        return
    res = min(s.resolution for s in spec.series)
    normal = timedelta(days=1) // res
    found = any(
        periods_in_day(d, spec.timezone, res) != normal
        for _, p in _payloads(src, ds)
        for d in _local_days(src, ds, p)
    )
    assert found, (
        f"sources/{src.manifest.id}/{ds} is period_indexed but no fixture is a "
        f"clock-change day (23 or 25 hours in {spec.timezone}). Record one: "
        f"ingest record {src.manifest.id} {ds} --date <last Sunday of March or "
        f"October> --name clock-change"
    )
