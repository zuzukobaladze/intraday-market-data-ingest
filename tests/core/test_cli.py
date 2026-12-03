import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest

from ingest import db
from ingest.cli import main
from ingest.manifest import DatasetSpec
from ingest.runner import scheduled_window

SOURCE_YAML = """\
id: demo
owner: me
description: Demo
terms: {url: "https://x", licence: open, redistribution: true}
http: {base_url: "https://example.com", rate_limit_per_minute: 10}
datasets:
  prices:
    schedule: "*/15 * * * *"
    timezone: Europe/Prague
    lookback: PT2H
    lookahead: PT1H
    freshness: PT1H
    period_indexed: false
    series:
      - {area: CZ, variable: price, unit: EUR, resolution: PT15M, min: 0, max: 10}
"""

SCRAPER = """\
from datetime import UTC, datetime

from ingest.sdk import Observation, ParseError


class Prices:
    def fetch(self, window, client):
        yield client.local_payload(
            b"1.5", media_type="text/plain", url="https://example.com/p"
        )

    def parse(self, raw):
        {body}


DATASETS = {{"prices": Prices()}}
"""
GOOD = (
    'return [Observation(area="CZ", variable="price", '
    "delivery_start=datetime(2026, 1, 2, tzinfo=UTC), value=1.5)]"
)
NOW = datetime(2026, 1, 3, 12, tzinfo=UTC)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return make_root(tmp_path, GOOD)


def make_root(tmp_path: Path, body: str) -> Path:
    folder = tmp_path / "sources" / "demo"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "source.yaml").write_text(SOURCE_YAML)
    (folder / "scraper.py").write_text(SCRAPER.format(body=body))
    return tmp_path / "sources"


def cli(root: Path, *args: str) -> int:
    return main(["--sources", str(root), *args], now=lambda: NOW)


@pytest.fixture(autouse=True)
def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv(
        "INGEST_RAW_S3_BUCKET", raising=False
    )  # these tests use a folder
    monkeypatch.setenv("INGEST_RAW_DIR", str(tmp_path / "raw"))


def test_scheduled_window_uses_lookback_and_lookahead() -> None:
    series = {"area": "A", "variable": "v", "unit": "u", "resolution": "PT1H"}
    spec = DatasetSpec.model_validate(
        {
            "schedule": "* * * * *",
            "timezone": "UTC",
            "lookback": "PT2H",
            "lookahead": "PT1H",
            "freshness": "PT1H",
            "period_indexed": False,
            "series": [{**series, "min": 0, "max": 1}],
        }
    )
    w = scheduled_window(spec, NOW)
    assert (w.start, w.end) == (NOW - timedelta(hours=2), NOW + timedelta(hours=1))


def test_list_needs_no_database_and_hides_nothing_enabled(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli(root, "list") == 0
    out = capsys.readouterr().out
    assert "demo" in out
    assert "prices" in out
    assert "*/15 * * * *" in out


def test_list_hides_disabled_unless_all(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (root / "demo" / "source.yaml").write_text(
        SOURCE_YAML.replace("owner: me", "owner: me\nenabled: false")
    )
    cli(root, "list")
    assert "demo" not in capsys.readouterr().out
    cli(root, "list", "--all")
    assert "demo" in capsys.readouterr().out


def test_missing_database_url_is_a_usage_error(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli(root, "run", "demo", "prices") == 2
    assert "DATABASE_URL" in capsys.readouterr().err


def test_unknown_source_lists_valid_names(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://unused")
    assert cli(root, "run", "nope", "prices") == 2
    err = capsys.readouterr().err
    assert "nope" in err
    assert "demo" in err
    assert len(err.strip().splitlines()) == 1


def test_unknown_dataset_lists_valid_names(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://unused")
    assert cli(root, "run", "demo", "nope") == 2
    err = capsys.readouterr().err
    assert "prices" in err
    assert len(err.strip().splitlines()) == 1


def test_backfill_needs_ordered_dates(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://unused")
    assert (
        cli(
            root,
            "backfill",
            "demo",
            "prices",
            "--from",
            "2026-01-05",
            "--to",
            "2026-01-01",
        )
        == 2
    )


@pytest.mark.integration
def test_run_exit_codes_window_and_log(
    tmp_path: Path,
    scratch_url: str,
    conn: psycopg.Connection,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("DATABASE_URL", scratch_url)
    caplog.set_level(logging.INFO)
    good = make_root(tmp_path / "good", GOOD)
    assert cli(good, "migrate") == 0
    assert cli(good, "run", "demo", "prices") == 0
    row = conn.execute(
        "select window_start, window_end, kind, outcome from ingest_run"
    ).fetchone()
    assert row is not None
    start, end, kind, outcome = row
    assert (start, end, kind, outcome) == (
        NOW - timedelta(hours=2),
        NOW + timedelta(hours=1),
        "scheduled",
        "ok",
    )
    line = caplog.messages[-1]
    for part in (
        "run_id=1 ",
        "source=demo",
        "dataset=prices",
        "kind=scheduled",
        "outcome=ok",
        "rows_parsed=1",
        "rows_inserted=1",
        "duration",
    ):
        assert part in line
    bad = make_root(tmp_path / "bad", "raise ParseError('fault\\nsecond line')")
    assert cli(bad, "run", "demo", "prices") == 3
    line = caplog.messages[-1]
    assert "run_id=2 " in line and line.endswith("error=ParseError: fault")


@pytest.mark.integration
@pytest.mark.parametrize(
    ("body", "code"),
    [
        ("raise ParseError('error document')", 3),
        (GOOD.replace("value=1.5", "value=99.0"), 3),  # outside the series' max 10
        ("raise RuntimeError('unexpected')", 1),
    ],
)
def test_run_exit_code_says_whether_a_retry_can_help(
    tmp_path: Path,
    scratch_url: str,
    conn: psycopg.Connection,
    monkeypatch: pytest.MonkeyPatch,
    body: str,
    code: int,
) -> None:
    """3: deterministic (validation or parse), a retry would fail the same way.
    1: anything else (fetch, database, unexpected), worth retrying."""
    monkeypatch.setenv("DATABASE_URL", scratch_url)
    assert cli(make_root(tmp_path, body), "run", "demo", "prices") == code


@pytest.mark.integration
def test_backfill_and_reparse_use_the_requested_days(
    tmp_path: Path,
    scratch_url: str,
    conn: psycopg.Connection,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    monkeypatch.setenv("DATABASE_URL", scratch_url)
    good = make_root(tmp_path / "good", GOOD)
    assert (
        cli(
            good,
            "backfill",
            "demo",
            "prices",
            "--from",
            "2026-01-01",
            "--to",
            "2026-01-02",
        )
        == 0
    )
    row = conn.execute("select window_start, window_end from ingest_run").fetchone()
    assert row is not None
    start, end = row
    # Prague is UTC+1 in January: local days 1..2 inclusive.
    assert (start, end) == (
        datetime(2025, 12, 31, 23, tzinfo=UTC),
        datetime(2026, 1, 2, 23, tzinfo=UTC),
    )
    assert (
        cli(
            good,
            "reparse",
            "demo",
            "prices",
            "--from",
            "2026-01-01",
            "--to",
            "2026-01-01",
        )
        == 0
    )
    row = conn.execute(
        "select window_start, window_end, kind from ingest_run order by id desc limit 1"
    ).fetchone()
    assert row is not None
    start, end, kind = row
    assert (start, end, kind) == (
        datetime(2026, 1, 1, tzinfo=UTC),
        datetime(2026, 1, 2, tzinfo=UTC),
        "reparse",
    )
    assert "kind=reparse" in caplog.messages[-1]
    assert "payloads_skipped=0" in caplog.messages[-1]


def _utc(month: int, day: int, hour: int) -> datetime:
    return datetime(2026, month, day, hour, tzinfo=UTC)


@pytest.mark.integration
@pytest.mark.parametrize(
    ("day", "start", "end"),
    [
        # Prague: clocks go back (25 h day) and forward (23 h day).
        ("2026-10-25", _utc(10, 24, 22), _utc(10, 25, 23)),
        ("2026-03-29", _utc(3, 28, 23), _utc(3, 29, 22)),
    ],
)
def test_backfill_window_on_clock_change_days(
    tmp_path: Path,
    scratch_url: str,
    conn: psycopg.Connection,
    monkeypatch: pytest.MonkeyPatch,
    day: str,
    start: datetime,
    end: datetime,
) -> None:
    monkeypatch.setenv("DATABASE_URL", scratch_url)
    good = make_root(tmp_path / "good", GOOD)
    assert cli(good, "backfill", "demo", "prices", "--from", day, "--to", day) == 0
    row = conn.execute("select window_start, window_end from ingest_run").fetchone()
    assert row == (start, end)


def test_unreachable_database_is_a_one_line_error_without_the_password(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:s3cret@127.0.0.1:1/mydb")
    # Retryable (1): a database that is down or failing over may be back for the retry.
    assert cli(root, "run", "demo", "prices") == 1
    err = capsys.readouterr().err.strip()
    assert len(err.splitlines()) == 1
    assert "s3cret" not in err
    assert "mydb" in err


def test_broken_source_folder_is_a_one_line_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "sources" / "bad").mkdir(parents=True)
    assert cli(tmp_path / "sources", "list") == 2
    err = capsys.readouterr().err.strip()
    assert len(err.splitlines()) == 1
    assert "source.yaml" in err


def test_malformed_database_url_is_a_one_line_error_without_the_password(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATABASE_URL", "u:s3cret@127.0.0.1")  # ProgrammingError
    assert cli(root, "run", "demo", "prices") == 2
    err = capsys.readouterr().err.strip()
    assert len(err.splitlines()) == 1
    assert "s3cret" not in err and "cannot reach the database" in err


def test_connect_has_a_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}

    def fake(url: str, **kw: object) -> None:
        seen.update(kw)
        raise psycopg.ProgrammingError("bad url postgresql://u:s3cret@h")

    monkeypatch.setattr(psycopg, "connect", fake)
    with pytest.raises(db.ConnectError) as e:
        db.connect("postgresql://u:s3cret@h")
    assert seen["connect_timeout"] == 10
    assert "s3cret" not in str(e.value)


def test_commands_load_only_the_requested_source(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    broken = root / "zzz"
    broken.mkdir()
    (broken / "source.yaml").write_text(SOURCE_YAML.replace("id: demo", "id: zzz"))
    (broken / "scraper.py").write_text("raise RuntimeError('broken source')\n")
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:s3cret@127.0.0.1:1/mydb")
    assert cli(root, "run", "demo", "prices") == 1
    assert "cannot reach the database" in capsys.readouterr().err
    assert cli(root, "golden", "demo", "prices") == 2
    assert "has no fixture" in capsys.readouterr().err
    assert cli(root, "run", "nope", "prices") == 2
    assert "valid sources: demo, zzz" in capsys.readouterr().err
    assert cli(root, "list") == 2  # list still loads (and reports) every source


def test_default_sources_directory_does_not_depend_on_the_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["list", "--all"]) == 0
    out = capsys.readouterr().out
    assert "example prices" in out and "ote " in out


def test_missing_sources_directory_is_a_one_line_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli(tmp_path / "nope", "list") == 2
    err = capsys.readouterr().err.strip()
    assert len(err.splitlines()) == 1 and "not found" in err


def test_malformed_s3_endpoint_is_a_one_line_usage_error(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://unused")
    monkeypatch.setenv("INGEST_RAW_S3_BUCKET", "b")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ENDPOINT_URL_S3", "user:hunter2@localhost:58333")
    assert cli(root, "run", "demo", "prices") == 2
    err = capsys.readouterr().err
    assert err.startswith("ingest: error:") and "AWS_ENDPOINT_URL_S3" in err
    assert err.count("\n") == 1 and "hunter2" not in err
