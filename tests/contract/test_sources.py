"""Contract tests, generated for every source and dataset in sources/ (enabled or not).

There is no per-source test code: add a source folder and these run for it. Read a
failure message as the next step to take. Logic lives in checks.py."""

import pytest

from ingest.registry import LoadedSource
from tests.contract import checks

FOUND, ERROR = checks.discover_all()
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


@every_dataset
def test_manifest_loads(src: LoadedSource, ds: str) -> None:
    checks.manifest_loads(src, ds)


@every_dataset
def test_manifest_has_no_placeholders(src: LoadedSource, ds: str) -> None:
    checks.manifest_has_no_placeholders(src, ds)


@every_dataset
def test_dataset_has_fixture(src: LoadedSource, ds: str) -> None:
    checks.dataset_has_fixture(src, ds)


@every_dataset
def test_fixture_within_size_limit(src: LoadedSource, ds: str) -> None:
    checks.fixture_within_size_limit(src, ds)


@every_dataset
def test_every_golden_has_a_fixture_and_vice_versa(src: LoadedSource, ds: str) -> None:
    checks.every_golden_has_a_fixture_and_vice_versa(src, ds)


@every_dataset
def test_parse_matches_golden(src: LoadedSource, ds: str) -> None:
    checks.parse_matches_golden(src, ds)


@every_dataset
def test_parse_is_deterministic(src: LoadedSource, ds: str) -> None:
    checks.parse_is_deterministic(src, ds)


@every_dataset
def test_parsed_output_validates(src: LoadedSource, ds: str) -> None:
    checks.parsed_output_validates(src, ds)


@every_dataset
def test_fixture_covers_at_most_one_delivery_day(src: LoadedSource, ds: str) -> None:
    checks.fixture_covers_at_most_one_delivery_day(src, ds)


@every_dataset
def test_some_fixture_yields_observations(src: LoadedSource, ds: str) -> None:
    checks.some_fixture_yields_observations(src, ds)


@every_dataset
def test_period_indexed_dataset_has_clock_change_fixture(
    src: LoadedSource, ds: str
) -> None:
    checks.period_indexed_dataset_has_clock_change_fixture(src, ds)
