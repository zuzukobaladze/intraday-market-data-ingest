"""The contract every source dataset must meet. Each check raises AssertionError whose
message tells the contributor the next command to run. test_sources.py runs them for
every source; test_devtools.py runs them against scaffolded sources."""

import json
import os
import pickle
import re
import subprocess
import sys
import tempfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx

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
from ingest.manifest import cron_interval, load_manifest
from ingest.registry import LoadedSource, discover
from ingest.runner import scheduled_window
from ingest.sdk import (
    Observation,
    ParseError,
    RawPayload,
    SourceClient,
    periods_in_day,
)
from ingest.validate import ValidationFailed, validate

PLACEHOLDER = "CHANGE-ME"
PLACEHOLDER_DATASET = "change_me"
ROOT = Path(__file__).resolve().parents[2] / "sources"
NOW = datetime(2026, 6, 10, 9, 30, tzinfo=UTC)  # the fixed "now" of the fetch check
# activeDeadlineSeconds of deploy/chart/ingest/templates/cronjobs.yaml: the cluster
# stops a Job, retries included, after this; tests/deploy/test_chart.py pins both.
JOB_DEADLINE_SECONDS = 600
HTML_ERROR = (
    b"<!DOCTYPE html>\n<html><head><title>503 Service Unavailable</title></head>\n"
    b"<body><h1>Service Unavailable</h1><p>Please try again later.</p></body></html>\n"
)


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


# Parses the payloads the parent pickled into a file, in a fresh process, and prints the
# rows in parse order. It loads the source the way discover() does.
_CHILD = """
import json, pickle, sys
from pathlib import Path
from ingest.registry import load_source
root, sid, ds = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
parse = load_source(root, sid).datasets[ds].parse
payloads = pickle.loads(Path(sys.argv[4]).read_bytes())
print(json.dumps([[o.model_dump(mode="json") for o in parse(p)] for p in payloads]))
"""
# shortcut: a small set can come out in the same order under all three seeds by chance;
# more seeds catch more, at one child process each per dataset.
_SEEDS = ("1", "2", "3")


def parse_is_deterministic(src: LoadedSource, ds: str) -> None:
    sid = src.manifest.id
    found = _payloads(src, ds)
    here: dict[str, list[dict[str, Any]]] = {}
    for name, payload in found:
        first = _parse(src, ds, payload)
        assert first == _parse(src, ds, payload), (
            f"sources/{sid}/{ds}: parse gave different results for "
            f"fixture '{name}' on two calls. parse must be pure: no clock, no "
            "randomness, no state kept between calls."
        )
        here[name] = [o.model_dump(mode="json") for o in first]
    if not here:
        return  # dataset_has_fixture reports this
    # Hash order is fixed within a process, so a set iterates the same way on both
    # calls above; another process with another PYTHONHASHSEED shows it. The payloads
    # go in a file, so the three children start and parse at the same time.
    names = ", ".join(here)
    with tempfile.TemporaryDirectory() as tmp:
        sent = Path(tmp) / "payloads.pickle"
        sent.write_bytes(pickle.dumps([payload for _, payload in found]))
        args = [sys.executable, "-c", _CHILD, str(src.path.parent), sid, ds, str(sent)]
        children = {
            seed: subprocess.Popen(
                args,
                env={**os.environ, "PYTHONHASHSEED": seed},
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            for seed in _SEEDS
        }
        results: dict[str, tuple[bytes, bytes]] = {}
        try:
            for seed, child in children.items():
                results[seed] = child.communicate(timeout=120)
        except subprocess.TimeoutExpired as e:
            for child in children.values():
                child.kill()
                child.wait()
            raise AssertionError(
                f"sources/{sid}/{ds}: parsing fixtures {names} in another process "
                f"(PYTHONHASHSEED={seed}) took longer than {e.timeout:.0f} s."
            ) from e
    for seed, (out, err) in results.items():
        assert children[seed].returncode == 0, (
            f"sources/{sid}/{ds}: parsing the fixtures in another process failed "
            f"(PYTHONHASHSEED={seed}): {err.decode(errors='replace').strip()[-2000:]}"
        )
        try:
            parsed = json.loads(out)
        except ValueError as e:
            raise AssertionError(
                f"sources/{sid}/{ds}: parsing fixtures {names} in another process "
                f"(PYTHONHASHSEED={seed}) printed something other than the rows; "
                f"parse must not print. Output starts: {out[:300]!r}"
            ) from e
        for (name, rows), there in zip(here.items(), parsed, strict=True):
            assert there == rows, (
                f"sources/{sid}/{ds}: parse gave other rows, or the same rows in "
                f"another order, for fixture '{name}' in another process "
                f"(PYTHONHASHSEED={seed}). parse must give the same rows in the same "
                "order in every process. The usual cause is iterating a set, or "
                "relying on hash order; sort, or keep a list or dict instead."
            )


def parsed_output_validates(src: LoadedSource, ds: str) -> None:
    spec = src.manifest.datasets[ds]
    for name, payload in _payloads(src, ds):
        try:
            validate(_parse(src, ds, payload), spec, payload.fetched_at)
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


def multi_request_dataset_has_clock_change_fixtures(src: LoadedSource, ds: str) -> None:
    """A day split over several requests is also tested on a 23- or 25-hour day."""
    names = fixture_names(src.path, ds)
    if "normal-2" not in names:
        return
    sid, spec = src.manifest.id, src.manifest.datasets[ds]
    tz = spec.timezone
    days: dict[date, list[str]] = {}
    for n in names:
        days.setdefault(_recorded(src, ds, n), []).append(n)

    def starts(group: list[str]) -> dict[tuple[str, str], list[datetime]]:
        found: dict[tuple[str, str], list[datetime]] = {}
        for n in group:
            for o in _parse(src, ds, read_fixture(src.path, ds, n)):
                found.setdefault((o.area, o.variable), []).append(o.delivery_start)
        return found

    # Only a series complete on the normal day must be complete on the clock-change
    # day: a series that by definition covers part of a day (a later auction) is exempt.
    normal_day = _recorded(src, ds, "normal")
    normal = starts([n for n in names if _NORMAL.fullmatch(n)])
    complete = {
        (s.area, s.variable)
        for s in spec.series
        if len(set(normal.get((s.area, s.variable), [])))
        == periods_in_day(normal_day, tz, s.resolution)
    }
    changes = [d for d in days if periods_in_day(d, tz, timedelta(hours=1)) != 24]
    assert changes, (
        f"sources/{sid}/{ds}: fetch makes several requests per day (fixture "
        f"'normal-2'), but no fixture was recorded for a clock-change day (23 or 25 "
        f"hours in {tz}), so the way fetch splits a day is never tested on one. "
        f"Record one: ingest record {sid} {ds} --date <last Sunday of March or "
        "October> --name clock-change"
    )
    for day in changes:
        found, problems = starts(days[day]), []
        for s in spec.series:
            got = found.get((s.area, s.variable), [])
            if twice := len(got) - len(set(got)):
                problems.append(f"{s.area}/{s.variable}: {twice} periods twice")
            full = periods_in_day(day, tz, s.resolution)
            if (s.area, s.variable) in complete and len(set(got)) != full:
                problems.append(f"{s.area}/{s.variable}: {len(set(got))} of {full}")
        assert not problems, (
            f"sources/{sid}/{ds}: on clock-change day {day}, fixtures "
            f"{', '.join(days[day])} together give {'; '.join(problems)}. Every period "
            "must come from exactly one request, and a series complete on the normal "
            "day must be complete here. Check how fetch splits the local day (slot "
            "edges in local time, never a fixed number of hours) and how parse reads "
            "the repeated or missing hour (the offset in each timestamp, or "
            "period_start_utc); re-record the day if it was recorded too early."
        )


def dataset_shows_a_not_published_answer(src: LoadedSource, ds: str) -> None:
    """A recorded "nothing yet" answer exists, and parse returns nothing for it."""
    sid = src.manifest.id
    names = fixture_names(src.path, ds)
    if not names:
        return  # dataset_has_fixture reports this
    command = f"ingest record {sid} {ds} --date <a day without data yet> --name"
    command += " not-published"
    shown = [n for n in names if n.startswith("not-published")]
    assert shown, (
        f"sources/{sid}/{ds} has no 'not-published' fixture, so nothing shows that "
        "parse returns nothing for the provider's 'nothing yet' answer, which every "
        "run whose window reaches past the latest published period gets. Run: "
        f"{command} with a future day. If the provider answers a future day with an "
        "error status and a fixed, non-empty body that means 'nothing yet' (e.g. 404 "
        "and 'no content available'), declare that status in source.yaml as "
        "http.not_published_status and record again. If it answers with values, or "
        "with an error whose body is empty or not fixed, stop and ask the human. "
        "Never add an exemption."
    )
    zone = ZoneInfo(src.manifest.datasets[ds].timezone)
    declared = src.manifest.http.not_published_status
    for n in shown:
        payload, day = read_fixture(src.path, ds, n), _recorded(src, ds, n)
        assert payload.status < 300 or payload.status in declared, (
            f"sources/{sid}/{ds}: fixture '{n}' was recorded with HTTP "
            f"{payload.status}, which source.yaml does not declare in "
            "http.not_published_status, so every real run that gets this answer "
            "fails with FetchError. Declare the status there again, or delete the "
            f"fixture and its golden and record a future day: {command}"
        )
        fetched = payload.fetched_at.astimezone(zone).date()
        assert day >= fetched, (
            f"sources/{sid}/{ds}: fixture '{n}' was recorded for {day}, before the day "
            f"it was fetched ({fetched}), so its empty answer may come from a wrong "
            "request rather than from a day the provider has not published. Delete it "
            f"and its golden and record a future day: {command}"
        )
        try:
            got = _parse(src, ds, payload)
        except ParseError as e:
            raise AssertionError(
                f"sources/{sid}/{ds}: parse raised ParseError on fixture '{n}' ({e}). "
                "A 'not published yet' answer must make parse return nothing, not fail "
                "the run: recognise its exact shape (for example an empty data list "
                "inside the usual envelope) and return no observations."
            ) from e
        assert not got, (
            f"sources/{sid}/{ds}: parse returned {len(got)} observations for '{n}'. A "
            "period the provider has not published yet is emitted as nothing, neither "
            "a value nor None (None is for a published period without a usable "
            "value). If the answer holds placeholder rows for unpublished periods, "
            "make parse skip them, with a comment; if that day really has data, "
            f"delete the fixture and its golden and record a later day: {command}"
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


def parse_rejects_non_payloads(src: LoadedSource, ds: str) -> None:
    """An empty body and an HTML error page must raise ParseError, with HTTP 200 and
    with each status the manifest declares in `http.not_published_status`."""
    sid = src.manifest.id
    found = _payloads(src, ds)
    base = (
        found[0][1]
        if found
        else RawPayload(
            content=b"",
            media_type="text/plain",
            url=src.manifest.http.base_url,
            status=200,
            fetched_at=NOW,
        )
    )
    shape = (
        "Check first that the response is the document you expect (its root element "
        "or header line) and raise ParseError otherwise."
    )
    for status in (200, *src.manifest.http.not_published_status):
        why = (
            f"so an outage would look like a day without data. {shape}"
            if status == 200
            else f"so any {status} page (a mistyped URL, an outage) would look like "
            "'not published yet'. Return nothing only for the provider's exact "
            "'nothing yet' body, as recorded in the not-published fixture, and raise "
            f"ParseError for any other body with HTTP {status}."
        )
        for what, content in (
            ("an empty body", b""),
            ("an HTML error page", HTML_ERROR),
        ):
            update = {"content": content, "media_type": "text/html", "status": status}
            raw = base.model_copy(update=update)
            try:
                got = _parse(src, ds, raw)
            except ParseError:
                continue
            except Exception as e:
                raise AssertionError(
                    f"sources/{sid}/{ds}: parse raised {type(e).__name__} on {what} "
                    f"(HTTP {status}). {shape}"
                ) from e
            raise AssertionError(
                f"sources/{sid}/{ds}: parse returned {len(got)} observations for "
                f"{what} (HTTP {status}) instead of raising ParseError, {why}"
            )


_NORMAL = re.compile(r"normal(-\d+)?")


def fetch_covers_the_scheduled_window(src: LoadedSource, ds: str) -> None:
    """Run fetch over one scheduled window; every request gets a recorded fixture."""
    found = _payloads(src, ds)
    if not found:
        return  # dataset_has_fixture reports this
    sid, spec, http = src.manifest.id, src.manifest.datasets[ds], src.manifest.http
    name, replay = found[0]
    calls: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        headers = {"Content-Type": replay.media_type}
        return httpx.Response(replay.status, content=replay.content, headers=headers)

    window = scheduled_window(spec, NOW)
    where = (
        f"sources/{sid}/{ds}: over the scheduled window {window.start:%Y-%m-%d %H:%M} "
        f"to {window.end:%Y-%m-%d %H:%M} UTC (lookback {spec.lookback}, lookahead "
        f"{spec.lookahead}), with every request answered by fixture '{name}'"
    )
    environ = {http.auth.secret_env: "contract-test"} if http.auth else {}
    with SourceClient(
        http,
        transport=httpx.MockTransport(respond),
        sleep=lambda seconds: None,  # never wait on the rate limiter here
        now=lambda: NOW,
        environ=environ,
    ) as client:
        try:
            got = list(src.datasets[ds].fetch(window, client))
        except Exception as e:
            raise AssertionError(
                f"{where}, fetch raised {type(e).__name__}: {e}. Fix fetch in "
                f"sources/{sid}/scraper.py; try it for real with: ingest run {sid} {ds}"
            ) from e
    # Payloads built without a request (the offline example) count as requests too.
    n = max(len(calls), len(got))
    days = window.local_days(spec.timezone)
    assert got, (
        f"{where}, fetch yielded nothing. Request every local day the window touches: "
        "loop over window.local_days(TZ)."
    )
    if spec.period_indexed:
        # Several requests per day: the dataset records normal, normal-2, ...
        names = fixture_names(src.path, ds)
        per_day = max(1, sum(1 for f in names if _NORMAL.fullmatch(f)))
        need = len(days) * per_day
        assert n >= need, (
            f"{where}, fetch made {n} request(s); a period_indexed dataset needs at "
            f"least {need}: {len(days)} local days ({days[0]} to {days[-1]}) x "
            f"{per_day} per day (the 'normal' fixtures). Loop over "
            "window.local_days(TZ) and make every request for each day."
        )
    interval = cron_interval(spec.schedule)
    seconds = n * 60 / http.rate_limit_per_minute
    if interval is not None and interval.total_seconds() < JOB_DEADLINE_SECONDS:
        limit = interval.total_seconds()
        what = f"the {interval} between runs of schedule {spec.schedule!r}"
        less_often = "run less often, "
    else:
        limit = JOB_DEADLINE_SECONDS
        what = (
            f"the Job's {JOB_DEADLINE_SECONDS} s deadline in the cluster, retries "
            "included (activeDeadlineSeconds in "
            "deploy/chart/ingest/templates/cronjobs.yaml)"
        )
        less_often = ""
    assert seconds <= limit, (
        f"{where}, fetch made {n} requests: at rate_limit_per_minute "
        f"{http.rate_limit_per_minute} they take {seconds:.0f} s, longer than "
        f"{what}. Make fewer requests per run: {less_often}a shorter lookback or "
        "lookahead, or larger requests; raise rate_limit_per_minute only to a rate "
        "the provider's terms or documentation allow."
    )
