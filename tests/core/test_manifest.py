from pathlib import Path

import pytest
from pydantic import TypeAdapter

from ingest.manifest import Cron, ManifestError, load_manifest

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
    secret_env: INGEST_SECRET_DEMO_KEY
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


@pytest.mark.parametrize(
    ("cron", "field"),
    [
        ("99 99 99 99 99", "minute"),
        ("0 24 * * *", "hour"),
        ("0 0 0 * *", "day"),
        ("0 0 * 13 *", "month"),
        ("0 0 * * 8", "weekday"),
        # Kubernetes rejects 7: Sunday is 0.
        ("0 0 * * 7", r"weekday .*0 for Sunday"),
        ("0 0 * * 5-7", "weekday"),
        # Non-ASCII digits pass str.isdigit() and int().
        ("\u0663 * * * *", "minute"),
        ("*/\u0663 * * * *", "minute"),
        ("*/15 * * * * *", "5"),
        ("* * * *", "5"),
        ("@hourly", "5"),
        ("0 0 * JAN *", "month"),
        ("0 0 * * MON", "weekday"),
        ("5-1 * * * *", "minute"),
        ("*/0 * * * *", "minute"),
        ("5/10 * * * *", "minute"),
        ("1,,2 * * * *", "minute"),
        # A step beyond the field's maximum, however large (Go's integer parse fails).
        ("*/99999999999999999999 * * * *", "minute"),
        ("*/60 * * * *", "minute"),
    ],
)
def test_bad_cron_fields(tmp_path: Path, cron: str, field: str) -> None:
    bad(tmp_path, VALID.replace('"*/15 * * * *"', f'"{cron}"'), field)


def test_good_cron_with_tabs(tmp_path: Path) -> None:
    load_manifest(
        write(tmp_path, VALID.replace('"*/15 * * * *"', '"*/15\t*  *\t*\t*"'))
    )


@pytest.mark.parametrize(
    "cron", ["*/15 * * * *", "0 6,18 * * 1-5", "30 2 1 */3 0", "0-30/10 * * * 6"]
)
def test_good_cron(tmp_path: Path, cron: str) -> None:
    load_manifest(write(tmp_path, VALID.replace('"*/15 * * * *"', f'"{cron}"')))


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


def test_dataset_id_must_be_identifier(tmp_path: Path) -> None:
    bad(tmp_path, VALID.replace("  prices:", '  "../x":'), "datasets")


@pytest.mark.parametrize(
    "old",
    [
        "owner: team@example.com",
        "licence: CC-BY-4.0",
        "area: CZ,",
        "variable: price,",
        "unit: EUR,",
    ],
)
def test_empty_strings_rejected(tmp_path: Path, old: str) -> None:
    new = old.split(":")[0] + ': ""' + ("," if old.endswith(",") else "")
    bad(tmp_path, VALID.replace(old, new, 1), "at least 1 character")


def test_duplicate_yaml_key(tmp_path: Path) -> None:
    bad(tmp_path, VALID + "owner: again\n", "duplicate key.*owner")


def test_not_utf8(tmp_path: Path) -> None:
    p = write(tmp_path, "")
    p.write_bytes(b"id: \xff\xfe\n")
    with pytest.raises(ManifestError, match=r"source\.yaml"):
        load_manifest(p)


@pytest.mark.parametrize("old", ["min: -500", "max: 4000"])
@pytest.mark.parametrize("bad_value", [".nan", ".inf", "-.inf"])
def test_non_finite_bounds(tmp_path: Path, old: str, bad_value: str) -> None:
    key = old.split(":")[0]
    bad(tmp_path, VALID.replace(old, f"{key}: {bad_value}"), "finite")


def test_unhashable_yaml_key(tmp_path: Path) -> None:
    with pytest.raises(ManifestError, match=r"source\.yaml"):
        load_manifest(write(tmp_path, "? [a, b]\n: 1\n"))


def test_lookahead_defaults_to_zero_and_parses(tmp_path: Path) -> None:
    from datetime import timedelta

    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    m0 = load_manifest(write(tmp_path / "a", VALID))
    assert m0.datasets["prices"].lookahead == timedelta(0)
    text = VALID.replace("lookback: P2D", "lookback: P2D\n    lookahead: P1D")
    m = load_manifest(write(tmp_path / "b", text))
    assert m.datasets["prices"].lookahead == timedelta(days=1)


def test_negative_lookahead_rejected(tmp_path: Path) -> None:
    text = VALID.replace("lookback: P2D", "lookback: P2D\n    lookahead: -PT1H")
    bad(tmp_path, text, "non-negative")


def test_period_indexed_is_required(tmp_path: Path) -> None:
    bad(tmp_path, VALID.replace("    period_indexed: true\n", ""), "period_indexed")


@pytest.mark.parametrize("word", ["NO", "ON", "YES", "OFF", "no"])
def test_yaml_boolean_area_gets_a_quoting_hint(tmp_path: Path, word: str) -> None:
    bad(
        tmp_path,
        VALID.replace("area: DE", f"area: {word}"),
        r'quote it, e\.g\. area: "NO"',
    )


@pytest.mark.parametrize(
    "name", ["DATABASE_URL", "DEMO_KEY", "INGEST_SECRET_", "ingest_secret_key"]
)
def test_secret_env_must_be_an_ingest_secret(tmp_path: Path, name: str) -> None:
    bad(tmp_path, VALID.replace("INGEST_SECRET_DEMO_KEY", name), "INGEST_SECRET_")


@pytest.mark.parametrize(
    "name", ["INGEST_SECRET_OTHER_KEY", "INGEST_SECRET_DEMO", "INGEST_SECRET_DEMO_"]
)
def test_secret_env_must_be_the_sources_own(tmp_path: Path, name: str) -> None:
    """Only the source's own variable is mounted into its pods; never another's."""
    bad(
        tmp_path,
        VALID.replace("INGEST_SECRET_DEMO_KEY", name),
        "must start with INGEST_SECRET_DEMO_",
    )


@pytest.mark.parametrize("resolution", ["PT2H", "P1D"])
def test_resolution_above_an_hour_is_not_supported_yet(
    tmp_path: Path, resolution: str
) -> None:
    text = VALID.replace("resolution: PT15M", f"resolution: {resolution}", 1)
    bad(tmp_path, text, "resolutions above PT1H are not supported yet")


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("url: https://example.com/terms", 'url: ""'),
        ("url: https://example.com/terms", "url: ftp://example.com/terms"),
        ("url: https://example.com/terms", "url: example.com/terms"),
        ("base_url: https://example.com/api", "base_url: ftp://example.com"),
        ("base_url: https://example.com/api", 'base_url: ""'),
    ],
)
def test_urls_must_be_http_or_https(tmp_path: Path, old: str, new: str) -> None:
    bad(tmp_path, VALID.replace(old, new), r"http:// or https://")


@pytest.mark.parametrize("sep", ["\x1c", "\x1d", "\x1e", "\x1f"])
def test_cron_fields_are_split_on_spaces_and_tabs_only(sep: str) -> None:
    """Go does not split on these; YAML rejects them, so test the validator itself."""
    with pytest.raises(ValueError, match="5-field"):
        TypeAdapter(Cron).validate_python(sep.join(["0", "*", "*", "*", "*"]))


def test_not_published_status_defaults_to_empty_and_parses(tmp_path: Path) -> None:
    path = write(tmp_path, VALID)
    assert load_manifest(path).http.not_published_status == []
    path.write_text(
        VALID.replace("  auth:", "  not_published_status: [404, 410]\n  auth:")
    )
    assert load_manifest(path).http.not_published_status == [404, 410]


@pytest.mark.parametrize(
    ("status", "why"),
    [
        (200, "4xx"),
        (302, "4xx"),
        (503, "4xx"),
        (401, "refused"),
        (403, "refused"),
        (429, "too many requests"),
    ],
)
def test_not_published_status_is_a_4xx_that_means_nothing_else(
    tmp_path: Path, status: int, why: str
) -> None:
    text = VALID.replace("  auth:", f"  not_published_status: [{status}]\n  auth:")
    bad(tmp_path, text, why)
