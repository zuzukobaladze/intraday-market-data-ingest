from collections.abc import Callable, Iterable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import httpx
import psycopg
import pytest

from ingest import db
from ingest.manifest import Manifest
from ingest.rawstore import FsRawStore
from ingest.registry import LoadedSource
from ingest.runner import RunResult, reparse_dataset, run_dataset
from ingest.sdk import (
    FetchError,
    HttpSpec,
    Observation,
    ParseError,
    RawPayload,
    SourceClient,
    Window,
)

pytestmark = pytest.mark.integration

T0 = datetime(2026, 1, 1, tzinfo=UTC)
D0 = datetime(2026, 1, 2, tzinfo=UTC)
WINDOW = Window(start=T0, end=T0 + timedelta(hours=2))
MANIFEST = Manifest.model_validate(
    {
        "id": "src",
        "owner": "me",
        "description": "d",
        "terms": {"url": "https://x", "licence": "open", "redistribution": True},
        "http": {"base_url": "https://example.com", "rate_limit_per_minute": 10},
        "datasets": {
            "ds": {
                "schedule": "*/5 * * * *",
                "timezone": "UTC",
                "lookback": "PT1H",
                "freshness": "PT1H",
                "period_indexed": False,
                "series": [
                    {
                        "area": "CZ",
                        "variable": "price",
                        "unit": "EUR",
                        "resolution": "PT15M",
                        "min": 0,
                        "max": 10,
                    }
                ],
            }
        },
    }
)


def payload(content: bytes = b"1.5", hours: float = 1) -> RawPayload:
    return RawPayload(
        content=content,
        media_type="text/plain",
        url="https://example.com/p",
        status=200,
        fetched_at=T0 + timedelta(hours=hours),
    )


def number(raw: RawPayload) -> list[Observation]:
    return [
        Observation(
            area="CZ", variable="price", delivery_start=D0, value=float(raw.content)
        )
    ]


class Fake:
    def __init__(
        self,
        payloads: list[RawPayload],
        parser: Callable[..., Iterable[Observation]] = number,
    ) -> None:
        self.payloads = payloads
        self.parser = parser
        self.fetch_calls = 0
        self.error: Exception | None = None

    def fetch(self, window: Window, client: SourceClient) -> Iterator[RawPayload]:
        self.fetch_calls += 1
        if self.error:
            raise self.error
        return iter(self.payloads)

    def parse(self, raw: RawPayload) -> Iterable[Observation]:
        return self.parser(raw)


@pytest.fixture
def client() -> Iterator[SourceClient]:
    with SourceClient(MANIFEST.http) as c:
        yield c


@pytest.fixture
def raw(tmp_path: Path) -> FsRawStore:
    return FsRawStore(tmp_path / "raw")


def source(fake: Fake) -> LoadedSource:
    return LoadedSource(MANIFEST, {"ds": fake}, Path("."))


def clock() -> Callable[[], datetime]:
    """Run start at T0, every later reading a day on: payloads at T0 + h fit."""
    readings = iter([T0])
    return lambda: next(readings, T0 + timedelta(days=1))


def run(
    fake: Fake,
    conn: psycopg.Connection,
    raw: FsRawStore,
    client: SourceClient,
    kind: Literal["scheduled", "backfill"] = "scheduled",
) -> RunResult:
    return run_dataset(
        source(fake),
        "ds",
        WINDOW,
        client=client,
        raw=raw,
        conn=conn,
        kind=kind,
        now=clock(),
    )


def values(conn: psycopg.Connection) -> list[tuple[Any, ...]]:
    return conn.execute(
        "select value, backfilled from observation order by known_at"
    ).fetchall()


def raw_count(tmp_path: Path) -> int:
    return len(list((tmp_path / "raw").rglob("*.raw")))


def last_run(conn: psycopg.Connection) -> tuple[Any, ...]:
    row = conn.execute(
        "select kind, outcome, rows_parsed, rows_inserted, error "
        "from ingest_run order by id desc limit 1"
    ).fetchone()
    assert row is not None
    return row


def test_happy_path_loads_with_known_at_and_resolvable_raw_ref(
    conn: psycopg.Connection, raw: FsRawStore, client: SourceClient, tmp_path: Path
) -> None:
    result = run(Fake([payload()]), conn, raw, client)
    assert (result.outcome, result.rows_parsed, result.rows_inserted, result.error) == (
        "ok",
        1,
        1,
        None,
    )
    row = conn.execute("select known_at, raw_ref from observation").fetchone()
    assert row is not None
    known_at, ref = row
    assert known_at == payload().fetched_at
    assert (tmp_path / "raw" / ref).read_bytes() == b"1.5"
    assert last_run(conn) == ("scheduled", "ok", 1, 1, None)


def test_second_identical_run_inserts_nothing(
    conn: psycopg.Connection, raw: FsRawStore, client: SourceClient
) -> None:
    fake = Fake([payload()])
    run(fake, conn, raw, client)
    again = run(fake, conn, raw, client)
    assert (again.outcome, again.rows_parsed, again.rows_inserted) == ("ok", 1, 0)


def test_no_observations_is_empty(
    conn: psycopg.Connection, raw: FsRawStore, client: SourceClient
) -> None:
    result = run(Fake([payload()], lambda r: []), conn, raw, client)
    assert (result.outcome, result.rows_parsed, result.rows_inserted) == ("empty", 0, 0)
    assert last_run(conn)[1] == "empty"


def test_a_declared_not_published_status_is_an_empty_run_and_is_stored(
    conn: psycopg.Connection, raw: FsRawStore
) -> None:
    spec = HttpSpec(
        base_url="https://example.com",
        rate_limit_per_minute=10,
        not_published_status=[404],
    )

    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, content=b"no content available")

    answer = httpx.MockTransport(respond)
    with SourceClient(spec, transport=answer, now=lambda: T0 + timedelta(hours=1)) as c:
        result = run(Fake([c.get("/p")], lambda r: []), conn, raw, c)
    assert (result.outcome, result.rows_parsed, result.error) == ("empty", 0, None)
    [(_, stored, _)] = raw.list("src", "ds", T0, T0 + timedelta(days=1))
    assert (stored.status, stored.content) == (404, b"no content available")


def test_second_payload_failing_parse_fails_run_and_keeps_raw(
    conn: psycopg.Connection, raw: FsRawStore, client: SourceClient, tmp_path: Path
) -> None:
    fake = Fake([payload(b"1.5", 1), payload(b"junk", 1.5), payload(b"2", 2)])
    result = run(fake, conn, raw, client)
    assert result.outcome == "failed"
    assert values(conn) == []
    assert raw_count(tmp_path) == 3
    assert last_run(conn)[1] == "failed"


def test_error_document_with_http_200_is_failed_not_empty(
    conn: psycopg.Connection, raw: FsRawStore, client: SourceClient
) -> None:
    def soap_fault(r: RawPayload) -> list[Observation]:
        if b"Fault" in r.content:
            raise ParseError("SOAP fault")
        return []

    result = run(Fake([payload(b"<Fault/>")], soap_fault), conn, raw, client)
    assert result.outcome == "failed"
    assert result.error is not None
    assert result.error.startswith("ParseError: SOAP fault")


def test_fetch_error_is_recorded_as_failed(
    conn: psycopg.Connection, raw: FsRawStore, client: SourceClient
) -> None:
    fake = Fake([])
    fake.error = FetchError("boom")
    result = run(fake, conn, raw, client)
    assert (result.outcome, result.error) == ("failed", "FetchError: boom")
    assert last_run(conn)[4] == "FetchError: boom"
    assert values(conn) == []


def test_fetch_error_is_worth_a_retry(
    conn: psycopg.Connection, raw: FsRawStore, client: SourceClient
) -> None:
    fake = Fake([])
    fake.error = FetchError("timeout")
    assert run(fake, conn, raw, client).deterministic is False


def test_changed_series_unit_is_a_deterministic_failure(
    conn: psycopg.Connection, raw: FsRawStore, client: SourceClient
) -> None:
    """A retry would meet the same stored unit: exit 3, not three fetches."""
    data = MANIFEST.model_dump()
    data["datasets"]["ds"]["series"][0]["unit"] = "MW"
    db.sync_series(conn, Manifest.model_validate(data), "ds")
    conn.commit()
    result = run(Fake([payload()]), conn, raw, client)
    assert (result.outcome, result.deterministic) == ("failed", True)
    assert result.error is not None and "unit changed" in result.error


class Fetching(Fake):
    def fetch(self, window: Window, client: SourceClient) -> Iterator[RawPayload]:
        yield client.get("/p")


def test_missing_source_secret_is_a_deterministic_failure(
    conn: psycopg.Connection, raw: FsRawStore
) -> None:
    """The variable is set at deployment, not between retries."""
    http = HttpSpec.model_validate(
        {
            "base_url": "https://example.com",
            "rate_limit_per_minute": 10,
            "auth": {
                "kind": "header",
                "name": "X-Key",
                "secret_env": "INGEST_SECRET_SRC_KEY",
            },
        }
    )
    with SourceClient(http, environ={}) as keyless:
        result = run(Fetching([]), conn, raw, keyless)
    assert (result.outcome, result.deterministic) == ("failed", True)
    assert result.error is not None and "INGEST_SECRET_SRC_KEY" in result.error


def test_error_is_truncated(
    conn: psycopg.Connection, raw: FsRawStore, client: SourceClient
) -> None:
    def boom(r: RawPayload) -> list[Observation]:
        raise ValueError("x" * 5000)

    result = run(Fake([payload()], boom), conn, raw, client)
    assert result.error is not None
    assert len(result.error) == 2000


def test_same_key_and_known_at_in_two_payloads_fails(
    conn: psycopg.Connection, raw: FsRawStore, client: SourceClient
) -> None:
    result = run(Fake([payload(b"1", 1), payload(b"2", 1)]), conn, raw, client)
    assert result.outcome == "failed"
    assert result.error is not None
    assert "duplicate" in result.error


def test_validation_failure_loads_nothing_and_keeps_raw(
    conn: psycopg.Connection, raw: FsRawStore, client: SourceClient, tmp_path: Path
) -> None:
    result = run(Fake([payload(b"99")]), conn, raw, client)
    assert result.outcome == "failed"
    assert raw_count(tmp_path) == 1
    assert values(conn) == []


def test_backfill_rows_are_flagged(
    conn: psycopg.Connection, raw: FsRawStore, client: SourceClient
) -> None:
    run(Fake([payload()]), conn, raw, client, kind="backfill")
    assert values(conn) == [(1.5, True)]
    assert last_run(conn)[0] == "backfill"


def test_reparse_overwrites_values_and_records_a_run(
    conn: psycopg.Connection, raw: FsRawStore, client: SourceClient, tmp_path: Path
) -> None:
    fake = Fake([payload()])
    run(fake, conn, raw, client)
    fake.parser = lambda r: [
        Observation(area="CZ", variable="price", delivery_start=D0, value=2.5)
    ]
    before = fake.fetch_calls
    result = reparse_dataset(
        source(fake), "ds", T0, T0 + timedelta(days=1), raw=raw, conn=conn
    )
    assert (result.outcome, result.rows_parsed, result.rows_inserted) == ("ok", 1, 1)
    assert values(conn) == [(2.5, False)]
    assert last_run(conn)[0] == "reparse"
    assert fake.fetch_calls == before
    assert raw_count(tmp_path) == 1


def test_reparse_keeps_the_backfilled_flag_of_the_original_run(
    conn: psycopg.Connection, raw: FsRawStore, client: SourceClient
) -> None:
    fake = Fake([payload(b"1.5", 1)])
    run(fake, conn, raw, client, kind="backfill")
    fake.payloads = [payload(b"3", 2)]
    run(fake, conn, raw, client, kind="scheduled")
    fake.parser = lambda r: [
        Observation(
            area="CZ", variable="price", delivery_start=D0, value=float(r.content) + 1
        )
    ]
    reparse_dataset(source(fake), "ds", T0, T0 + timedelta(days=1), raw=raw, conn=conn)
    assert values(conn) == [(2.5, True), (4.0, False)]


def test_reparse_failure_is_recorded(
    conn: psycopg.Connection, raw: FsRawStore, client: SourceClient
) -> None:
    fake = Fake([payload()])
    run(fake, conn, raw, client)
    fake.parser = lambda r: [
        Observation(area="XX", variable="price", delivery_start=D0, value=1)
    ]
    result = reparse_dataset(
        source(fake), "ds", T0, T0 + timedelta(days=1), raw=raw, conn=conn
    )
    assert result.outcome == "failed"
    assert last_run(conn)[:2] == ("reparse", "failed")
    assert values(conn) == [(1.5, False)]


def test_mid_fetch_failure_keeps_payloads_already_yielded(
    conn: psycopg.Connection, raw: FsRawStore, client: SourceClient, tmp_path: Path
) -> None:
    class Dying(Fake):
        def fetch(self, window: Window, client: SourceClient) -> Iterator[RawPayload]:
            yield payload(b"1", 1)
            yield payload(b"2", 2)
            raise FetchError("connection lost")

    result = run(Dying([]), conn, raw, client)
    assert (result.outcome, result.error) == ("failed", "FetchError: connection lost")
    assert raw_count(tmp_path) == 2
    assert values(conn) == []
    assert last_run(conn)[1] == "failed"


def test_database_error_in_load_is_rolled_back_then_recorded(
    conn: psycopg.Connection,
    raw: FsRawStore,
    client: SourceClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(c: psycopg.Connection, rows: Any, **kw: Any) -> int:
        # A real Postgres error that aborts the transaction (foreign key violation).
        c.execute(
            "insert into observation (series_id, delivery_start, known_at, raw_ref,"
            " run_id) values (-1, now(), now(), 'x', %s)",
            (kw["run_id"],),
        )
        return 0

    monkeypatch.setattr(db, "load_observations", broken)
    result = run(Fake([payload()]), conn, raw, client)
    assert result.outcome == "failed"
    assert result.error is not None
    assert "ForeignKeyViolation" in result.error
    assert last_run(conn)[1] == "failed"
    assert values(conn) == []
    assert conn.execute("select count(*) from series").fetchone() == (0,)
    assert conn.execute("select 1").fetchone() == (1,)


def test_nul_bytes_in_an_error_do_not_make_it_unrecordable(
    conn: psycopg.Connection, raw: FsRawStore, client: SourceClient
) -> None:
    def boom(r: RawPayload) -> list[Observation]:
        raise ValueError("bad\x00byte")

    result = run(Fake([payload()], boom), conn, raw, client)
    assert result.outcome == "failed"
    assert last_run(conn)[4] == "ValueError: badbyte"


def test_validation_reasons_name_the_payload(
    conn: psycopg.Connection, raw: FsRawStore, client: SourceClient
) -> None:
    result = run(Fake([payload(b"1", 1), payload(b"99", 2)]), conn, raw, client)
    assert result.error is not None
    assert "-1.raw" in result.error
    assert "-0.raw" not in result.error


def test_payload_fetched_before_the_run_started_fails_the_run(
    conn: psycopg.Connection, raw: FsRawStore, client: SourceClient, tmp_path: Path
) -> None:
    # Real clock: a payload stamped 2026-01-01 cannot belong to a run started now.
    result = run_dataset(
        source(Fake([payload()])),
        "ds",
        WINDOW,
        client=client,
        raw=raw,
        conn=conn,
        kind="scheduled",
    )
    assert result.outcome == "failed"
    assert result.error is not None and "fetched_at" in result.error
    assert raw_count(tmp_path) == 0
    assert values(conn) == []


def test_payload_fetched_in_the_future_fails_the_run(
    conn: psycopg.Connection, raw: FsRawStore, client: SourceClient
) -> None:
    tomorrow = datetime.now(UTC) + timedelta(days=1)
    future = payload().model_copy(update={"fetched_at": tomorrow})
    result = run_dataset(
        source(Fake([future])),
        "ds",
        WINDOW,
        client=client,
        raw=raw,
        conn=conn,
        kind="scheduled",
    )
    assert result.outcome == "failed"
    assert result.error is not None and "fetched_at" in result.error


def test_published_after_fetched_at_fails_the_run(
    conn: psycopg.Connection, raw: FsRawStore, client: SourceClient
) -> None:
    def look_ahead(r: RawPayload) -> list[Observation]:
        return [
            Observation(
                area="CZ",
                variable="price",
                delivery_start=D0,
                value=1.0,
                source_published_at=D0,  # the delivery time, after the fetch
            )
        ]

    result = run(Fake([payload()], look_ahead), conn, raw, client)
    assert result.outcome == "failed"
    assert result.error is not None and "source_published_at" in result.error


def fault_or_number(r: RawPayload) -> list[Observation]:
    if b"Fault" in r.content:
        raise ParseError("SOAP fault")
    return number(r)


def reparse_day(fake: Fake, conn: psycopg.Connection, raw: FsRawStore) -> RunResult:
    return reparse_dataset(
        source(fake), "ds", T0, T0 + timedelta(days=1), raw=raw, conn=conn
    )


def test_reparse_skips_stored_error_documents_and_counts_them(
    conn: psycopg.Connection, raw: FsRawStore, client: SourceClient
) -> None:
    fake = Fake([payload(b"1.5", 1)], fault_or_number)
    run(fake, conn, raw, client)
    fake.payloads = [payload(b"<Fault/>", 2)]
    assert run(fake, conn, raw, client).outcome == "failed"  # its raw is kept
    result = reparse_day(fake, conn, raw)
    assert (result.outcome, result.rows_parsed, result.skipped) == ("ok", 1, 1)
    assert values(conn) == [(1.5, False)]


def test_reparse_fails_when_every_payload_is_skipped(
    conn: psycopg.Connection, raw: FsRawStore, client: SourceClient
) -> None:
    fake = Fake([payload(b"<Fault/>", 1)], fault_or_number)
    assert run(fake, conn, raw, client).outcome == "failed"
    result = reparse_day(fake, conn, raw)
    assert result.outcome == "failed"
    assert result.error is not None and "ParseError" in result.error
    assert result.skipped == 1


def test_reparse_removes_rows_the_fixed_parser_no_longer_emits(
    conn: psycopg.Connection, raw: FsRawStore, client: SourceClient
) -> None:
    fake = Fake([payload(b"1.5", 1)])  # wrongly placed at D0
    run(fake, conn, raw, client)
    fixed = D0 + timedelta(minutes=15)
    fake.parser = lambda r: [
        Observation(
            area="CZ", variable="price", delivery_start=fixed, value=float(r.content)
        )
    ]
    assert reparse_day(fake, conn, raw).outcome == "ok"
    assert conn.execute("select delivery_start, value from observation").fetchall() == [
        (fixed, 1.5)
    ]


def test_reparse_reads_the_run_kind_from_the_raw_store(
    conn: psycopg.Connection, raw: FsRawStore, client: SourceClient
) -> None:
    fake = Fake([payload(b"1.5", 1)])
    run(fake, conn, raw, client, kind="backfill")
    # A rebuilt database: no run records, only the raw payloads (the replay log).
    conn.execute("truncate observation, ingest_run, series restart identity cascade")
    conn.commit()
    assert reparse_day(fake, conn, raw).outcome == "ok"
    assert values(conn) == [(1.5, True)]


def dead_row(
    conn: psycopg.Connection, age: str, dataset: str = "ds", kind: str = "scheduled"
) -> int:
    """An ingest_run row with no outcome, started `age` ago: its process died."""
    row = conn.execute(
        "insert into ingest_run (source, dataset, kind, window_start, window_end, "
        "started_at) values ('src', %s, %s, %s, %s, clock_timestamp() - %s::interval) "
        "returning id",
        (dataset, kind, WINDOW.start, WINDOW.end, age),
    ).fetchone()
    assert row is not None
    conn.commit()
    return int(row[0])


def run_row(conn: psycopg.Connection, run_id: int) -> tuple[Any, ...]:
    row = conn.execute(
        "select outcome, error, finished_at is not null from ingest_run where id = %s",
        (run_id,),
    ).fetchone()
    assert row is not None
    return row


@pytest.mark.parametrize("dead_kind", ["scheduled", "backfill"])
@pytest.mark.parametrize("kind", ["scheduled", "backfill"])
def test_a_run_closes_its_datasets_abandoned_runs(
    conn: psycopg.Connection,
    raw: FsRawStore,
    client: SourceClient,
    kind: Literal["scheduled", "backfill"],
    dead_kind: str,
) -> None:
    dead = dead_row(conn, "20 minutes", kind=dead_kind)
    result = run(Fake([payload()]), conn, raw, client, kind=kind)
    outcome, error, finished = run_row(conn, dead)
    assert (outcome, finished) == ("failed", True)
    assert "abandoned" in error
    assert run_row(conn, result.run_id)[:2] == ("ok", None)


def test_a_young_run_without_outcome_may_be_alive_and_is_left_open(
    conn: psycopg.Connection, raw: FsRawStore, client: SourceClient
) -> None:
    # A run of the same dataset still fetching while this one runs (seen in chaos).
    live = dead_row(conn, "5 minutes")
    run(Fake([payload()]), conn, raw, client)
    assert run_row(conn, live) == (None, None, False)


def test_another_datasets_abandoned_run_is_left_to_that_dataset(
    conn: psycopg.Connection, raw: FsRawStore, client: SourceClient
) -> None:
    other = dead_row(conn, "1 hour", dataset="other")
    run(Fake([payload()]), conn, raw, client)
    assert run_row(conn, other) == (None, None, False)
