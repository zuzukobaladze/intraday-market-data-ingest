from pathlib import Path

import pytest

from ingest.manifest import ManifestError, load_manifest

VALID = """\
id: demo
owner: team@example.com
description: Demo source
terms:
  url: https://example.com/terms
  licence: CC-BY-4.0
  redistribution: true
http:
  base_url: https://example.com/api
  rate_limit_per_minute: 30
  auth:
    kind: header
    name: X-Key
    secret_env: DEMO_KEY
datasets:
  prices:
    schedule: "*/15 * * * *"
    timezone: Europe/Prague
    lookback: P2D
    freshness: PT30M
    period_indexed: true
    series:
      - {area: CZ, variable: price, unit: EUR, resolution: PT15M, min: -500, max: 4000}
      - {area: DE, variable: price, unit: EUR, resolution: PT15M, min: -500, max: 4000}
"""


def write(tmp_path: Path, text: str, folder: str = "demo") -> Path:
    d = tmp_path / folder
    d.mkdir()
    p = d / "source.yaml"
    p.write_text(text)
    return p


def bad(tmp_path: Path, text: str, match: str) -> None:
    with pytest.raises(ManifestError, match=match):
        load_manifest(write(tmp_path, text))


def test_valid_manifest_loads(tmp_path: Path) -> None:
    m = load_manifest(write(tmp_path, VALID))
    assert m.id == "demo"
    assert m.enabled is True
    assert m.datasets["prices"].freshness.total_seconds() == 1800
    assert len(m.datasets["prices"].series) == 2
    assert m.http.auth is not None
    assert m.http.secret_params == []


def test_missing_terms(tmp_path: Path) -> None:
    start = VALID.index("terms:")
    end = VALID.index("http:")
    bad(tmp_path, VALID[:start] + VALID[end:], "terms")


def test_missing_owner(tmp_path: Path) -> None:
    bad(tmp_path, VALID.replace("owner: team@example.com\n", ""), "owner")


def test_unknown_top_level_key(tmp_path: Path) -> None:
    bad(tmp_path, VALID + "surprise: 1\n", "surprise")


def test_bad_cron(tmp_path: Path) -> None:
    bad(tmp_path, VALID.replace('"*/15 * * * *"', '"every day"'), "cron")


def test_bad_timezone(tmp_path: Path) -> None:
    bad(tmp_path, VALID.replace("Europe/Prague", "Mars/Base"), "time zone")


def test_duplicate_series(tmp_path: Path) -> None:
    bad(tmp_path, VALID.replace("area: DE", "area: CZ"), "duplicate")


def test_min_not_below_max(tmp_path: Path) -> None:
    bad(tmp_path, VALID.replace("max: 4000", "max: -500"), "min")


def test_id_must_match_folder(tmp_path: Path) -> None:
    with pytest.raises(ManifestError, match="folder"):
        load_manifest(write(tmp_path, VALID, folder="other"))


def test_non_positive_duration(tmp_path: Path) -> None:
    bad(tmp_path, VALID.replace("freshness: PT30M", "freshness: PT0S"), "positive")


def test_invalid_yaml(tmp_path: Path) -> None:
    bad(tmp_path, "id: [", "source.yaml")
