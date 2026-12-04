"""Contract tests, generated for every source and dataset in sources/ (enabled or not).

There is no per-source test code: add a source folder and these run for it. Read a
failure message as the next step to take. Logic lives in checks.py, which is bound by
name here BEFORE any scraper code is imported, so a scraper cannot swap the checks."""

import pytest

from ingest.registry import LoadedSource
from tests.contract.checks import (
    dataset_has_fixture,
    dataset_shows_a_not_published_answer,
    declared_pairs,
    discover_all,
    every_declared_series_appears_in_some_golden,
    every_fixture_has_raw_and_meta,
    every_golden_has_a_fixture_and_vice_versa,
    fetch_covers_the_scheduled_window,
    fixture_covers_at_most_one_delivery_day,
    fixture_within_size_limit,
    manifest_has_no_placeholders,
    manifest_loads,
    multi_request_dataset_has_clock_change_fixtures,
    parse_is_deterministic,
    parse_matches_golden,
    parse_rejects_non_payloads,
    parsed_output_validates,
    period_indexed_dataset_has_clock_change_fixture,
    some_fixture_yields_observations,
)

FOUND, ERROR = discover_all()  # imports scrapers: keep after the imports above
CASES = [
    pytest.param(src, ds, id=f"{sid}/{ds}")
    for sid, src in FOUND.items()
    for ds in src.manifest.datasets
]
every_dataset = pytest.mark.parametrize(("src", "ds"), CASES)


def test_manifest_loads_all_sources() -> None:
    assert ERROR is None, (
        f"sources/ could not be loaded: {ERROR}. Fix that source folder "
        "(source.yaml fields, scraper.py imports, DATASETS keys = manifest datasets)."
    )


def test_every_declared_dataset_is_tested() -> None:
    tested = {(sid, ds) for sid, src in FOUND.items() for ds in src.datasets}
    expected = declared_pairs()
    assert tested == expected, (
        f"contract tests cover {sorted(tested)} but source.yaml files declare "
        f"{sorted(expected)}. A source failed to load or a dataset went missing: "
        "see test_manifest_loads_all_sources and the failing test_manifest_loads."
    )


@every_dataset
def test_manifest_loads(src: LoadedSource, ds: str) -> None:
    manifest_loads(src, ds)


@every_dataset
def test_manifest_has_no_placeholders(src: LoadedSource, ds: str) -> None:
    manifest_has_no_placeholders(src, ds)


@every_dataset
def test_dataset_has_fixture(src: LoadedSource, ds: str) -> None:
    dataset_has_fixture(src, ds)


@every_dataset
def test_every_fixture_has_raw_and_meta(src: LoadedSource, ds: str) -> None:
    every_fixture_has_raw_and_meta(src, ds)


@every_dataset
def test_fixture_within_size_limit(src: LoadedSource, ds: str) -> None:
    fixture_within_size_limit(src, ds)


@every_dataset
def test_every_golden_has_a_fixture_and_vice_versa(src: LoadedSource, ds: str) -> None:
    every_golden_has_a_fixture_and_vice_versa(src, ds)


@every_dataset
def test_parse_matches_golden(src: LoadedSource, ds: str) -> None:
    parse_matches_golden(src, ds)


@every_dataset
def test_parse_is_deterministic(src: LoadedSource, ds: str) -> None:
    parse_is_deterministic(src, ds)


@every_dataset
def test_parsed_output_validates(src: LoadedSource, ds: str) -> None:
    parsed_output_validates(src, ds)


@every_dataset
def test_fixture_covers_at_most_one_delivery_day(src: LoadedSource, ds: str) -> None:
    fixture_covers_at_most_one_delivery_day(src, ds)


@every_dataset
def test_some_fixture_yields_observations(src: LoadedSource, ds: str) -> None:
    some_fixture_yields_observations(src, ds)


@every_dataset
def test_every_declared_series_appears_in_some_golden(
    src: LoadedSource, ds: str
) -> None:
    every_declared_series_appears_in_some_golden(src, ds)


@every_dataset
def test_period_indexed_dataset_has_clock_change_fixture(
    src: LoadedSource, ds: str
) -> None:
    period_indexed_dataset_has_clock_change_fixture(src, ds)


@every_dataset
def test_multi_request_dataset_has_clock_change_fixtures(
    src: LoadedSource, ds: str
) -> None:
    multi_request_dataset_has_clock_change_fixtures(src, ds)


@every_dataset
def test_dataset_shows_a_not_published_answer(src: LoadedSource, ds: str) -> None:
    dataset_shows_a_not_published_answer(src, ds)


@every_dataset
def test_parse_rejects_non_payloads(src: LoadedSource, ds: str) -> None:
    parse_rejects_non_payloads(src, ds)


@every_dataset
def test_fetch_covers_the_scheduled_window(src: LoadedSource, ds: str) -> None:
    fetch_covers_the_scheduled_window(src, ds)
