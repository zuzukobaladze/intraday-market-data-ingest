"""The contract every source dataset must meet. Each check raises AssertionError whose
message tells the contributor the next command to run. test_sources.py runs them for
every source; test_devtools.py runs them against scaffolded sources."""

import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from ingest.devtools.fixtures import (
    MAX_FIXTURE_BYTES,
    fixture_dir,
    fixture_names,
    golden_path,
    golden_rows,
    incomplete_fixtures,
    off_day_message,
    read_fixture,
    recorded_date,
    unrecorded_message,
)
from ingest.manifest import load_manifest
from ingest.registry import LoadedSource, discover
from ingest.sdk import Observation, RawPayload, periods_in_day
from ingest.validate import ValidationFailed, validate

PLACEHOLDER = "CHANGE-ME"
PLACEHOLDER_DATASET = "change_me"
ROOT = Path(__file__).resolve().parents[2] / "sources"


def discover_all(root: Path = ROOT) -> tuple[dict[str, LoadedSource], str | None]:
    """Every source in `root`, or the reason none could be loaded.

    Catches BaseException on purpose: scraper code runs at import, and a pytest skip
    or exit raised there must become a failing test, not a silent pass.
    """
    try:
        return discover(root), None
    except KeyboardInterrupt:
        raise
    except BaseException as e:
        return {}, f"{type(e).__name__}: {e}"


def declared_pairs(root: Path = ROOT) -> set[tuple[str, str]]:
    """(source, dataset) pairs read from the manifests, without importing scrapers."""
    return {
        (folder.name, ds)
        for folder in sorted(root.iterdir())
        if folder.is_dir() and not folder.name.startswith(("_", "."))
        for ds in load_manifest(folder / "source.yaml").datasets
    }


def _payloads(src: LoadedSource, ds: str) -> list[tuple[str, RawPayload]]:
    return [(n, read_fixture(src.path, ds, n)) for n in fixture_names(src.path, ds)]


def _parse(src: LoadedSource, ds: str, payload: RawPayload) -> list[Observation]:
    return list(src.datasets[ds].parse(payload))


def _golden(src: LoadedSource, ds: str, name: str) -> list[dict[str, Any]]:
    path = golden_path(src.path, ds, name)
    assert path.is_file(), (
        f"{src.manifest.id}/{ds}: fixture '{name}' has no golden file. "
        f"Run: ingest golden {src.manifest.id} {ds} --name {name}"
    )
    loaded: list[dict[str, Any]] = json.loads(path.read_text())
    return loaded


def manifest_loads(src: LoadedSource, ds: str) -> None:
    load_manifest(src.path / "source.yaml")  # raises ManifestError with the reason
    assert ds in src.manifest.datasets and ds in src.datasets, (
        f"sources/{src.manifest.id}: dataset '{ds}' must be in both source.yaml "
        "(datasets) and scraper.py (DATASETS), with the same keys."
    )


def manifest_has_no_placeholders(src: LoadedSource, ds: str) -> None:
    text = json.dumps(src.manifest.model_dump(mode="json"))
    assert (
        PLACEHOLDER not in text and PLACEHOLDER_DATASET not in src.manifest.datasets
    ), (
        f"sources/{src.manifest.id}/source.yaml still contains {PLACEHOLDER} or the "
        f"dataset id {PLACEHOLDER_DATASET}. Replace every placeholder (owner, "
        "description, terms, http, dataset name, series) with real values; rename the "
        "dataset in scraper.py DATASETS too."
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


def _recorded(src: LoadedSource, ds: str, name: str) -> date:
    day = recorded_date(src.path, ds, name)
    assert day is not None, unrecorded_message(src.manifest.id, ds, name)
    return day


def fixture_covers_at_most_one_delivery_day(src: LoadedSource, ds: str) -> None:
    """Every observation of a fixture lies on the local day it was recorded for."""
    tz = src.manifest.datasets[ds].timezone
    for name, payload in _payloads(src, ds):
        day = _recorded(src, ds, name)
        problem = off_day_message(
            _parse(src, ds, payload),
            day,
            tz,
            f"sources/{src.manifest.id}/{ds}: '{name}'",
        )
        assert problem is None, problem


def some_fixture_yields_observations(src: LoadedSource, ds: str) -> None:
    sid = src.manifest.id
    names = fixture_names(src.path, ds)
    if not names:
        return  # dataset_has_fixture reports this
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
    sid, tz = src.manifest.id, spec.timezone
    tried: list[str] = []
    for name, payload in _payloads(src, ds):
        day = _recorded(src, ds, name)
        observations = _parse(src, ds, payload)
        for s in spec.series:
            expected = periods_in_day(day, tz, s.resolution)
            if expected == timedelta(days=1) // s.resolution:
                continue  # an ordinary day for this series
            got = sum(
                1 for o in observations if (o.area, o.variable) == (s.area, s.variable)
            )
            if got == expected:
                return
            tried.append(f"'{name}' ({day}) {s.area}/{s.variable}: {got} of {expected}")
    if not tried:
        raise AssertionError(
            f"sources/{sid}/{ds} is period_indexed but no fixture was recorded for a "
            f"clock-change day (23 or 25 hours in {tz}). Record one: ingest record "
            f"{sid} {ds} --date <last Sunday of March or October> --name clock-change"
        )
    raise AssertionError(
        f"sources/{sid}/{ds}: a clock-change fixture exists but parse does not yield "
        f"every period of that day ({'; '.join(tried)}). Two possible causes: the "
        f"fixture was recorded for the wrong day (re-record it with ingest record), "
        f"or parse places periods on the wrong day or drops periods (time zone or "
        f"clock-change handling): build delivery_start with period_start_utc(day, "
        f"index, tz) from ingest.sdk."
    )


def every_declared_series_appears_in_some_golden(src: LoadedSource, ds: str) -> None:
    names = fixture_names(src.path, ds)
    if not names:
        return  # dataset_has_fixture reports this
    seen = {
        (r["area"], r["variable"])
        for n in names
        if golden_path(src.path, ds, n).is_file()
        for r in _golden(src, ds, n)
    }
    missing = [
        f"{s.area}/{s.variable}"
        for s in src.manifest.datasets[ds].series
        if (s.area, s.variable) not in seen
    ]
    assert not missing, (
        f"sources/{src.manifest.id}/{ds}: declared series {', '.join(missing)} never "
        f"appear in any golden. Record a day that has them (ingest record "
        f"{src.manifest.id} {ds} --date YYYY-MM-DD --name <name>), fix parse so it "
        "emits them, or remove them from source.yaml."
    )


def every_fixture_has_raw_and_meta(src: LoadedSource, ds: str) -> None:
    broken = incomplete_fixtures(src.path, ds)
    assert not broken, (
        f"sources/{src.manifest.id}/{ds}: {', '.join(p.name for p in broken)} has no "
        f"partner file (every fixture is a .raw plus a .meta.json). Delete it and "
        f"record again: ingest record {src.manifest.id} {ds} --date YYYY-MM-DD "
        f"--name {broken[0].name.split('.')[0]}"
    )
