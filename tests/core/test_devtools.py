import json
import shutil
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import pytest

from ingest.cli import main
from ingest.devtools.fixtures import (
    AuthoringError,
    FetchFailed,
    fixture_dir,
    fixture_names,
    golden_path,
    read_fixture,
)
from ingest.devtools.golden import golden
from ingest.devtools.record import record
from ingest.devtools.scaffold import new_source
from ingest.registry import LoadedSource, discover
from ingest.sdk import ParseError, RawPayload, SourceClient
from tests.contract import checks
from tests.core.test_cli import SOURCE_YAML

SCRAPER = """\
from datetime import UTC, datetime

from ingest.sdk import Observation, RawPayload

CONTENTS = {contents}


class Prices:
    def fetch(self, window, client):
        for c in CONTENTS:
            yield RawPayload(
                content=c, media_type="text/plain", url="https://example.com/p",
                status=200, fetched_at=datetime(2026, 1, 1, 12, tzinfo=UTC),
            )

    def parse(self, raw):
        return [Observation(
            area="CZ", variable="price",
            delivery_start=datetime(2026, 1, 2, tzinfo=UTC), value=float(raw.content),
        )]


DATASETS = {{"prices": Prices()}}
"""


def demo(tmp_path: Path, contents: list[bytes]) -> LoadedSource:
    d = tmp_path / "demo"
    d.mkdir()
    (d / "source.yaml").write_text(SOURCE_YAML)
    (d / "scraper.py").write_text(SCRAPER.format(contents=contents))
    return discover(tmp_path)["demo"]


def client(src: LoadedSource) -> SourceClient:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise AssertionError("record must not call the network here")

    return SourceClient(src.manifest.http, transport=httpx.MockTransport(refuse))


def test_new_source_creates_a_loadable_source(tmp_path: Path) -> None:
    new_source(tmp_path, "foo")
    src = discover(tmp_path)["foo"]
    assert (src.path / "fixtures" / ".gitkeep").exists()
    assert (src.path / "expected" / ".gitkeep").exists()
    assert list(src.datasets) == list(src.manifest.datasets)


def test_new_source_refuses_existing_and_invalid_ids(tmp_path: Path) -> None:
    new_source(tmp_path, "foo")
    with pytest.raises(AuthoringError, match="already exists"):
        new_source(tmp_path, "foo")
    for bad in ("Foo", "1foo", "a-b", "../x", ""):
        with pytest.raises(AuthoringError, match="must match"):
            new_source(tmp_path, bad)


def test_scaffolded_source_fails_the_contract(tmp_path: Path) -> None:
    new_source(tmp_path, "foo")
    src = discover(tmp_path)["foo"]
    ds = next(iter(src.datasets))
    with pytest.raises(AssertionError, match=r"ingest record foo \w+ --date"):
        checks.dataset_has_fixture(src, ds)
    with pytest.raises(AssertionError, match="CHANGE-ME"):
        checks.manifest_has_no_placeholders(src, ds)


def test_record_writes_numbered_fixtures_and_refuses_to_overwrite(
    tmp_path: Path,
) -> None:
    src = demo(tmp_path, [b"1.5", b"2.5"])
    written = record(src, "prices", date(2026, 1, 2), "normal", client(src))
    assert written == ["normal", "normal-2"]
    assert fixture_names(src.path, "prices") == ["normal", "normal-2"]
    with pytest.raises(AuthoringError, match="already exists"):
        record(src, "prices", date(2026, 1, 2), "normal", client(src))


def test_record_refuses_oversize_payload_and_writes_nothing(tmp_path: Path) -> None:
    src = demo(tmp_path, [b"1.5", b"9" * 65537])
    with pytest.raises(AuthoringError, match="narrower"):
        record(src, "prices", date(2026, 1, 2), "big", client(src))
    assert fixture_names(src.path, "prices") == []


def test_golden_round_trips_through_the_contract(tmp_path: Path) -> None:
    src = demo(tmp_path, [b"1.5"])
    record(src, "prices", date(2026, 1, 2), "normal", client(src))
    summary = golden(src, "prices", None)
    assert "normal: 1 observations" in summary
    assert "CZ/price" in summary
    text = golden_path(src.path, "prices", "normal").read_text()
    assert text.endswith("\n") and json.loads(text)[0]["value"] == 1.5
    assert json.loads(text)[0]["delivery_start"] == "2026-01-02T00:00:00Z"
    checks.parse_matches_golden(src, "prices")
    checks.every_golden_has_a_fixture_and_vice_versa(src, "prices")
    checks.parse_is_deterministic(src, "prices")


def test_golden_refuses_output_that_fails_validation(tmp_path: Path) -> None:
    src = demo(tmp_path, [b"99"])  # manifest allows 0..10
    record(src, "prices", date(2026, 1, 2), "bad", client(src))
    with pytest.raises(AuthoringError, match="outside"):
        golden(src, "prices", None)
    assert not golden_path(src.path, "prices", "bad").exists()


def test_cli_commands(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = str(tmp_path)
    assert main(["--sources", root, "new-source", "foo"]) == 0
    assert "ingest record foo" in capsys.readouterr().out
    assert main(["--sources", root, "new-source", "foo"]) == 2
    assert "already exists" in capsys.readouterr().err
    src = demo(tmp_path, [b"1.5"])
    when = ["--date", "2026-01-02", "--name", "normal"]
    assert main(["--sources", root, "record", "demo", "prices", *when]) == 0
    assert "ingest golden demo prices" in capsys.readouterr().out
    assert main(["--sources", root, "golden", "demo", "prices"]) == 0
    assert golden_path(src.path, "prices", "normal").exists()
    assert main(["--sources", root, "record", "demo", "prices", *when]) == 2


EXAMPLE = Path("sources/example")
DROP_PERIODS = (
    "            if int(period) > 96:\n                continue\n"
    "            yield Observation("
)


def example(
    tmp_path: Path, file: str = "scraper.py", old: str = "", new: str = ""
) -> LoadedSource:
    """A scratch copy of sources/example (without fixtures), optionally patched."""
    dest = tmp_path / "example"
    ignore = shutil.ignore_patterns("__pycache__", "fixtures", "expected")
    shutil.copytree(EXAMPLE, dest, ignore=ignore)
    text = (dest / file).read_text()
    assert old in text, f"patch target not found in {file}: {old!r}"
    (dest / file).write_text(text.replace(old, new))
    return discover(tmp_path)["example"]


NOT_PUBLISHED_DAY = date(2031, 1, 1)  # after the example's generated data ends


def record_both(src: LoadedSource) -> None:
    record(src, "prices", date(2026, 6, 10), "normal", client(src))
    record(src, "prices", date(2026, 10, 25), "clock-change-autumn", client(src))


def test_unpatched_example_copy_passes_the_whole_contract(tmp_path: Path) -> None:
    src = example(tmp_path)
    record_both(src)
    record(src, "prices", NOT_PUBLISHED_DAY, "not-published", client(src))
    golden(src, "prices", None)
    run_every_check(src, "prices")


def run_every_check(src: LoadedSource, ds: str) -> None:
    for name in dir(checks):
        fn = getattr(checks, name)
        own = getattr(fn, "__module__", "") == checks.__name__
        if own and name[0] != "_" and name not in ("discover_all", "declared_pairs"):
            fn(src, ds)


def test_parser_that_drops_clock_change_periods_is_caught(tmp_path: Path) -> None:
    src = example(
        tmp_path,
        old="            yield Observation(",
        new=DROP_PERIODS,
    )
    record_both(src)
    summary = golden(src, "prices", None)
    assert "CZ/price: 96 of 100 periods" in summary
    assert "CZ/price: 96 of 96 periods" in summary
    with pytest.raises(AssertionError, match=r"(?s)wrong day.*period_start_utc"):
        checks.period_indexed_dataset_has_clock_change_fixture(src, "prices")


def test_parser_that_ignores_its_payload_is_caught(tmp_path: Path) -> None:
    src = example(
        tmp_path,
        old="date.fromisoformat(day)",
        new="date(2026, 10, 25)",
    )
    record_both(src)
    with pytest.raises(
        AssertionError, match=r"(?s)recorded for 2026-06-10.*period_start_utc"
    ):
        checks.fixture_covers_at_most_one_delivery_day(src, "prices")
    with pytest.raises(
        AuthoringError, match=r"(?s)recorded for 2026-06-10.*period_start_utc"
    ):
        golden(src, "prices", None)
    assert not golden_path(src.path, "prices", "normal").exists()


def test_parser_that_iterates_a_set_is_caught(tmp_path: Path) -> None:
    # In one process both calls agree and the golden comparison sorts rows; only
    # another process (another hash seed) shows the order change.
    src = example(
        tmp_path, old="for line in lines[1:]:", new="for line in set(lines[1:]):"
    )
    record_both(src)
    golden(src, "prices", None)
    checks.parse_matches_golden(src, "prices")
    with pytest.raises(AssertionError, match=r"(?s)another process.*iterating a set"):
        checks.parse_is_deterministic(src, "prices")


def test_parser_that_prints_fails_with_a_clear_message(tmp_path: Path) -> None:
    src = example(
        tmp_path,
        old="for line in lines[1:]:",
        new="print(1)\n        for line in lines[1:]:",
    )
    record_both(src)
    with pytest.raises(
        AssertionError, match=r"(?s)PYTHONHASHSEED=1.*parse must not print"
    ):
        checks.parse_is_deterministic(src, "prices")


def test_golden_summary_shows_local_time(tmp_path: Path) -> None:
    src = demo(tmp_path, [b"1.5"])
    record(src, "prices", date(2026, 1, 2), "normal", client(src))
    summary = golden(src, "prices", None)
    assert "2026-01-02T00:00:00Z (2026-01-02T01:00:00+01:00)" in summary
    assert "CZ/price: 1 of 96 periods" in summary


def test_record_stores_the_date_without_changing_the_payload(tmp_path: Path) -> None:
    src = demo(tmp_path, [b"1.5"])
    record(src, "prices", date(2026, 1, 2), "normal", client(src))
    meta = json.loads(
        (fixture_dir(src.path, "prices") / "normal.meta.json").read_text()
    )
    assert meta["recorded_for"] == "2026-01-02"
    assert "recorded_for" not in read_fixture(src.path, "prices", "normal").model_dump()


def test_fixture_without_recorded_date_must_be_rerecorded(tmp_path: Path) -> None:
    src = demo(tmp_path, [b"1.5"])
    record(src, "prices", date(2026, 1, 2), "normal", client(src))
    path = fixture_dir(src.path, "prices") / "normal.meta.json"
    meta = json.loads(path.read_text())
    del meta["recorded_for"]
    path.write_text(json.dumps(meta))
    with pytest.raises(AssertionError, match="ingest record demo prices"):
        checks.fixture_covers_at_most_one_delivery_day(src, "prices")
    with pytest.raises(AuthoringError, match="ingest record demo prices"):
        golden(src, "prices", None)


def test_half_a_fixture_is_one_clear_failure(tmp_path: Path) -> None:
    src = demo(tmp_path, [b"1.5"])
    record(src, "prices", date(2026, 1, 2), "normal", client(src))
    (fixture_dir(src.path, "prices") / "normal.meta.json").unlink()
    with pytest.raises(AssertionError, match=r"normal\.raw.*ingest record demo prices"):
        checks.every_fixture_has_raw_and_meta(src, "prices")


def test_declared_series_must_appear_in_a_golden(tmp_path: Path) -> None:
    src = example(
        tmp_path,
        "source.yaml",
        "    series:\n",
        "    series:\n      - {area: CZ, variable: load, unit: MW, "
        "resolution: PT15M, min: 0, max: 9}\n",
    )
    record_both(src)
    golden(src, "prices", None)
    with pytest.raises(AssertionError, match="CZ/load"):
        checks.every_declared_series_appears_in_some_golden(src, "prices")


def test_no_fixture_defers_to_the_no_fixture_message(tmp_path: Path) -> None:
    new_source(tmp_path, "foo")
    src = discover(tmp_path)["foo"]
    for check in (
        checks.some_fixture_yields_observations,
        checks.every_declared_series_appears_in_some_golden,
    ):
        check(src, "change_me")


def test_placeholder_dataset_id_is_flagged(tmp_path: Path) -> None:
    new_source(tmp_path, "foo")
    manifest = tmp_path / "foo" / "source.yaml"
    manifest.write_text(manifest.read_text().replace("CHANGE-ME", "done"))
    src = discover(tmp_path)["foo"]
    with pytest.raises(AssertionError, match="change_me"):
        checks.manifest_has_no_placeholders(src, "change_me")


def test_new_source_rejects_python_keywords(tmp_path: Path) -> None:
    with pytest.raises(AuthoringError, match="keyword"):
        new_source(tmp_path, "class")


def test_record_reports_unwritten_fetch(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    new_source(tmp_path, "foo")
    src = discover(tmp_path)["foo"]
    with pytest.raises(FetchFailed, match=r"write fetch in sources/foo/scraper\.py"):
        record(src, "change_me", date(2026, 1, 2), "n", client(src))
    args = ["--sources", str(tmp_path), "record", "foo", "change_me"]
    assert main([*args, "--date", "2026-01-02", "--name", "n"]) == 1
    assert "write fetch" in capsys.readouterr().err


def test_record_reports_fetch_errors_as_one_line(tmp_path: Path) -> None:
    src = demo(tmp_path, [b"1"])
    scraper = src.path / "scraper.py"
    text = scraper.read_text().replace(
        "for c in CONTENTS:",
        'raise FetchError("GET https://x failed: 503")\n        for c in CONTENTS:',
    )
    scraper.write_text(
        text.replace("import Observation,", "import FetchError, Observation,")
    )
    src = discover(tmp_path)["demo"]
    with pytest.raises(FetchFailed, match="503"):
        record(src, "prices", date(2026, 1, 2), "n", client(src))


def test_example_parse_rejects_a_malformed_line() -> None:
    from sources.example.scraper import DATASETS

    raw = RawPayload(
        content=b"date,period,value\n2026-06-10,x,1",
        media_type="text/csv",
        url="https://example.invalid/p",
        status=200,
        fetched_at=datetime(2026, 6, 11, tzinfo=UTC),
    )
    with pytest.raises(ParseError, match="malformed"):
        list(DATASETS["prices"].parse(raw))


def test_discovery_cannot_be_skipped_by_a_scraper(tmp_path: Path) -> None:
    new_source(tmp_path, "foo")
    scraper = tmp_path / "foo" / "scraper.py"
    scraper.write_text('import pytest\n\npytest.skip("x", allow_module_level=True)\n')
    found, error = checks.discover_all(tmp_path)
    assert found == {} and error is not None and "Skipped" in error
    assert checks.declared_pairs(tmp_path) == {("foo", "change_me")}


FIRST_DAY_ONLY = "for day in window.local_days(TZ)[:1]:"


def test_fetch_that_requests_only_the_first_day_is_caught(tmp_path: Path) -> None:
    src = example(tmp_path, old="for day in window.local_days(TZ):", new=FIRST_DAY_ONLY)
    record_both(src)
    golden(src, "prices", None)
    with pytest.raises(AssertionError, match=r"(?s)1 request.*3 local days"):
        checks.fetch_covers_the_scheduled_window(src, "prices")


def test_fetch_of_a_multi_request_dataset_must_cover_every_day(tmp_path: Path) -> None:
    ote = Path(__file__).parents[2] / "sources" / "ote"
    shutil.copytree(ote, tmp_path / "ote", ignore=shutil.ignore_patterns("__pycache__"))
    src = discover(tmp_path)["ote"]
    checks.fetch_covers_the_scheduled_window(src, "ida_prices")  # all days: passes
    scraper = src.path / "scraper.py"
    scraper.write_text(
        scraper.read_text().replace(
            "for day in window.local_days(TZ):", "for day in window.local_days(TZ)[:3]:"
        )
    )
    src = discover(tmp_path)["ote"]
    with pytest.raises(
        AssertionError, match=r"(?s)9 request.*at least 12.*4 local days.*3 per day"
    ):
        checks.fetch_covers_the_scheduled_window(src, "ida_prices")


def test_fetch_that_raises_is_caught(tmp_path: Path) -> None:
    src = example(tmp_path)
    record_both(src)
    (src.path / "scraper.py").write_text(
        (src.path / "scraper.py")
        .read_text()
        .replace(
            "        for day in window.local_days(TZ):",
            "        if window.end > window.start:\n"
            "            raise ValueError('boom')\n"
            "        for day in window.local_days(TZ):",
        )
    )
    src = discover(tmp_path)["example"]
    with pytest.raises(AssertionError, match=r"(?s)fetch raised ValueError: boom.*run"):
        checks.fetch_covers_the_scheduled_window(src, "prices")


def test_fetch_slower_than_the_schedule_is_caught(tmp_path: Path) -> None:
    src = example(
        tmp_path,
        "source.yaml",
        'schedule: "0 * * * *"',
        'schedule: "*/1 * * * *"',
    )
    text = (src.path / "source.yaml").read_text()
    (src.path / "source.yaml").write_text(
        text.replace("rate_limit_per_minute: 60", "rate_limit_per_minute: 1")
    )
    src = discover(tmp_path)["example"]
    record_both(src)
    with pytest.raises(AssertionError, match=r"(?s)3 requests.*180 s.*0:01:00"):
        checks.fetch_covers_the_scheduled_window(src, "prices")


def test_fetch_check_uses_the_client_without_waiting(tmp_path: Path) -> None:
    src = demo(tmp_path, [b"1.5"])
    record(src, "prices", date(2026, 1, 2), "normal", client(src))
    scraper = src.path / "scraper.py"
    scraper.write_text(
        scraper.read_text().replace(
            "for c in CONTENTS:",
            "for _ in range(200):\n            yield client.get('/p')\n"
            "        for c in CONTENTS:",
        )
    )
    src = discover(tmp_path)["demo"]
    # 201 requests at 10 per minute is 1206 s: too slow for */15, yet no real sleep.
    with pytest.raises(AssertionError, match="rate_limit_per_minute"):
        checks.fetch_covers_the_scheduled_window(src, "prices")


@pytest.mark.parametrize(("extra", "fits"), [(120, False), (80, True)])
def test_fetch_must_fit_the_job_deadline(
    tmp_path: Path, extra: int, fits: bool
) -> None:
    src = demo(tmp_path, [b"1.5"])
    record(src, "prices", date(2026, 1, 2), "normal", client(src))
    for file, old, new in [
        ("source.yaml", '"*/15 * * * *"', '"0 6 * * *"'),
        (
            "scraper.py",
            "for c in CONTENTS:",
            f"for _ in range({extra}):\n"
            "            yield client.get('/p')\n        for c in CONTENTS:",
        ),
    ]:
        path = src.path / file
        path.write_text(path.read_text().replace(old, new))
    src = discover(tmp_path)["demo"]
    # A daily schedule has no interval to compare with; at 10 per minute, 121
    # requests take 726 s, past the Job's 600 s deadline; 81 take 486 s.
    if fits:
        checks.fetch_covers_the_scheduled_window(src, "prices")
    else:
        with pytest.raises(
            AssertionError, match=r"(?s)121 requests.*726 s.*600 s deadline.*fewer"
        ):
            checks.fetch_covers_the_scheduled_window(src, "prices")


def test_parse_must_reject_an_empty_body_and_an_html_page(tmp_path: Path) -> None:
    src = demo(tmp_path, [b"1.5"])
    record(src, "prices", date(2026, 1, 2), "normal", client(src))
    with pytest.raises(AssertionError, match=r"(?s)raised ValueError.*ParseError"):
        checks.parse_rejects_non_payloads(src, "prices")
    src = example(
        tmp_path / "ex",
        old="if not lines or lines[0] != ",
        new="if False and lines[0] != ",
    )
    with pytest.raises(AssertionError, match=r"returned 0 observations.*empty body"):
        checks.parse_rejects_non_payloads(src, "prices")


def test_scaffolded_source_rejects_non_payloads(tmp_path: Path) -> None:
    new_source(tmp_path, "foo")
    src = discover(tmp_path)["foo"]
    checks.parse_rejects_non_payloads(src, "change_me")
    checks.fetch_covers_the_scheduled_window(src, "change_me")


def test_a_not_published_answer_must_be_recorded(tmp_path: Path) -> None:
    src = example(tmp_path)
    record_both(src)
    hint = (
        r"(?s)no 'not-published' fixture.*"
        r"ingest record example prices --date .* --name not-published.*error.*"
        r"http\.not_published_status"
    )
    with pytest.raises(AssertionError, match=hint):
        checks.dataset_shows_a_not_published_answer(src, "prices")
    record(src, "prices", NOT_PUBLISHED_DAY, "not-published", client(src))
    checks.dataset_shows_a_not_published_answer(src, "prices")


def test_a_not_published_fixture_must_parse_to_nothing(tmp_path: Path) -> None:
    src = demo(tmp_path, [b"1.5"])
    record(src, "prices", date(2026, 1, 2), "not-published", client(src))
    with pytest.raises(AssertionError, match=r"1 observations for 'not-published'"):
        checks.dataset_shows_a_not_published_answer(src, "prices")
    src = example(
        tmp_path / "ex",
        old="        for line in lines[1:]:",
        new="        if len(lines) == 1:\n            raise ParseError('no rows')\n"
        "        for line in lines[1:]:",
    )
    record(src, "prices", NOT_PUBLISHED_DAY, "not-published", client(src))
    with pytest.raises(AssertionError, match=r"(?s)raised ParseError.*return nothing"):
        checks.dataset_shows_a_not_published_answer(src, "prices")


def test_a_not_published_fixture_must_be_a_future_day(tmp_path: Path) -> None:
    # An empty answer for a day already past may come from a wrong request.
    src = example(tmp_path, old="date(2030, 12, 31)", new="date(2020, 12, 31)")
    record(src, "prices", date(2021, 1, 1), "not-published", client(src))
    hint = r"(?s)recorded for 2021-01-01, before the day it was fetched.*future day"
    with pytest.raises(AssertionError, match=hint):
        checks.dataset_shows_a_not_published_answer(src, "prices")


# A provider that answers a day without data with HTTP 404 and a fixed body, declared
# in the manifest as http.not_published_status. {nothing_yet} decides that body.
NOTHING_YET = """\
from datetime import UTC, datetime

from ingest.sdk import Observation, ParseError


class Prices:
    def fetch(self, window, client):
        for day in window.local_days("Europe/Prague"):
            yield client.get("/price", params={{"date": str(day)}})

    def parse(self, raw):
        if raw.status == 404:
            if {nothing_yet}:
                return []
            raise ParseError("an unexpected 404 page")
        try:
            value = float(raw.content)
        except ValueError:
            raise ParseError("not a number") from None
        return [Observation(
            area="CZ", variable="price",
            delivery_start=datetime(2026, 1, 2, tzinfo=UTC), value=value,
        )]


DATASETS = {{"prices": Prices()}}
"""
EXACT_BODY = 'raw.content == b"no content available"'


def nothing_yet(tmp_path: Path, check: str = EXACT_BODY) -> LoadedSource:
    d = tmp_path / "demo"
    d.mkdir()
    old = "rate_limit_per_minute: 10}"
    assert old in SOURCE_YAML
    yaml = SOURCE_YAML.replace(old, old[:-1] + ", not_published_status: [404]}")
    (d / "source.yaml").write_text(yaml)
    (d / "scraper.py").write_text(NOTHING_YET.format(nothing_yet=check))
    return discover(tmp_path)["demo"]


def answering(src: LoadedSource, status: int, body: bytes) -> SourceClient:
    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, content=body)

    return SourceClient(
        src.manifest.http,
        transport=httpx.MockTransport(respond),
        now=lambda: datetime(2026, 1, 1, 12, tzinfo=UTC),
    )


def test_a_declared_not_published_status_passes_the_whole_contract(
    tmp_path: Path,
) -> None:
    src = nothing_yet(tmp_path)
    nothing = answering(src, 404, b"no content available")
    record(src, "prices", date(2026, 1, 3), "not-published", nothing)
    assert read_fixture(src.path, "prices", "not-published").status == 404
    # The only fixture, so the fetch check replays the 404 through the client.
    checks.fetch_covers_the_scheduled_window(src, "prices")
    record(src, "prices", date(2026, 1, 2), "normal", answering(src, 200, b"1.5"))
    golden(src, "prices", None)
    run_every_check(src, "prices")


def test_a_not_published_fixture_status_must_stay_declared(tmp_path: Path) -> None:
    src = nothing_yet(tmp_path)
    nothing = answering(src, 404, b"no content available")
    record(src, "prices", date(2026, 1, 3), "not-published", nothing)
    checks.dataset_shows_a_not_published_answer(src, "prices")
    (src.path / "source.yaml").write_text(SOURCE_YAML)  # the declaration removed
    src = discover(tmp_path)["demo"]
    hint = r"(?s)'not-published' was recorded with HTTP 404.*http\.not_published_status"
    with pytest.raises(AssertionError, match=hint):
        checks.dataset_shows_a_not_published_answer(src, "prices")


def test_parse_must_reject_any_other_body_with_a_declared_status(
    tmp_path: Path,
) -> None:
    src = nothing_yet(tmp_path, check="True")  # any 404 would look like "nothing yet"
    hint = r"returned 0 observations for an empty body \(HTTP 404\)"
    with pytest.raises(AssertionError, match=hint):
        checks.parse_rejects_non_payloads(src, "prices")


# A dataset whose fetch splits each local day into two requests (local 00-12, 12-24),
# with a null value on every full hour. {end} computes the end of a slot.
SLOTS = """\
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from ingest.sdk import Observation, ParseError

TZ = ZoneInfo("Europe/Prague")


class Prices:
    def fetch(self, window, client):
        for day in window.local_days("Europe/Prague"):
            nxt = day + timedelta(days=1)
            edges = [(day, time(0)), (day, time(12)), (nxt, time(0))]
            for first, last in zip(edges, edges[1:]):
                start = datetime.combine(*first, TZ).astimezone(UTC)
                end = {end}
                lines, t = [], start
                while t < end:
                    lines.append(f"{{t.isoformat()}},{{'' if t.minute == 0 else 1}}")
                    t += timedelta(minutes=15)
                yield client.local_payload(
                    "\\n".join(lines).encode(), media_type="text/csv",
                    url=f"https://example.com/p?from={{start.isoformat()}}",
                )

    def parse(self, raw):
        if not raw.content.strip() or raw.content.lstrip().startswith(b"<"):
            raise ParseError("not the expected CSV")
        for line in raw.content.decode().splitlines():
            t, v = line.split(",")
            yield Observation(
                area="CZ", variable="price", delivery_start=datetime.fromisoformat(t),
                value=float(v) if v else None,
            )


DATASETS = {{"prices": Prices()}}
"""
RIGHT_END = "datetime.combine(*last, TZ).astimezone(UTC)"


def slots(
    tmp_path: Path, end: str = RIGHT_END, clock_change: bool = True
) -> LoadedSource:
    d = tmp_path / "demo"
    d.mkdir(parents=True)
    (d / "source.yaml").write_text(SOURCE_YAML)
    (d / "scraper.py").write_text(SLOTS.format(end=end))
    src = discover(tmp_path)["demo"]
    record(src, "prices", date(2026, 6, 10), "normal", client(src))
    if clock_change:
        record(src, "prices", date(2026, 10, 25), "clock-change", client(src))
    return src


def test_golden_summary_totals_a_split_day_and_counts_nulls(tmp_path: Path) -> None:
    summary = golden(slots(tmp_path), "prices", None)
    assert "  CZ/price: 48 of 96 periods, 12 null, min 1.0, max 1.0" in summary
    assert "normal + normal-2 (2026-06-10), per day: 96 observations" in summary
    assert "  CZ/price: 96 of 96 periods, 24 null, min 1.0, max 1.0" in summary
    assert "clock-change + clock-change-2 (2026-10-25), per day" in summary
    assert "  CZ/price: 100 of 100 periods, 25 null" in summary


def test_multi_request_dataset_needs_a_clock_change_day(tmp_path: Path) -> None:
    src = slots(tmp_path, clock_change=False)
    hint = r"(?s)normal-2.*clock-change day.*ingest record demo prices --date"
    with pytest.raises(AssertionError, match=hint):
        checks.multi_request_dataset_has_clock_change_fixtures(src, "prices")
    checks.multi_request_dataset_has_clock_change_fixtures(
        slots(tmp_path / "ok"), "prices"
    )


def test_slots_that_assume_a_24_hour_day_are_caught(tmp_path: Path) -> None:
    # Slot edges computed in UTC: on the 25-hour day an hour is missing ...
    src = slots(tmp_path / "gap", end="start + timedelta(hours=12)")
    with pytest.raises(
        AssertionError, match=r"(?s)2026-10-25.*96 of 100.*fetch splits"
    ):
        checks.multi_request_dataset_has_clock_change_fixtures(src, "prices")
    # ... or two requests return the same periods.
    src = slots(tmp_path / "overlap", end="start + timedelta(hours=14)")
    with pytest.raises(AssertionError, match=r"(?s)2026-10-25.*4 periods twice"):
        checks.multi_request_dataset_has_clock_change_fixtures(src, "prices")


def test_hand_edited_fixture_says_to_record_again(tmp_path: Path) -> None:
    src = demo(tmp_path, [b"1.5"])
    record(src, "prices", date(2026, 1, 2), "normal", client(src))
    golden(src, "prices", None)
    (fixture_dir(src.path, "prices") / "normal.raw").write_bytes(b"2.5")
    hint = r"(?s)sha256.*never edited by hand.*ingest record demo prices"
    with pytest.raises(AuthoringError, match=hint):
        golden(src, "prices", None)
    with pytest.raises(AuthoringError, match=hint):
        checks.parse_matches_golden(src, "prices")
