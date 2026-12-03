import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest

from ingest import db
from ingest.manifest import Manifest
from ingest.sdk import Window
from tests.core.conftest import scratch_db

pytestmark = pytest.mark.integration

T0 = datetime(2026, 1, 1, tzinfo=UTC)
D0 = datetime(2026, 1, 2, tzinfo=UTC)


def _at(hours: float) -> datetime:
    return T0 + timedelta(hours=hours)


def _manifest(
    unit: str = "MW", resolution: str = "PT15M", freshness: str = "PT1H"
) -> Manifest:
    return Manifest.model_validate(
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
                    "freshness": freshness,
                    "period_indexed": False,
                    "series": [
                        {
                            "area": "CZ",
                            "variable": "price",
                            "unit": unit,
                            "resolution": resolution,
                            "min": 0,
                            "max": 10,
                        }
                    ],
                }
            },
        }
    )


@pytest.fixture
def sid(conn: psycopg.Connection) -> int:
    return db.sync_series(conn, _manifest(), "ds")[("ds", "CZ", "price")]


@pytest.fixture
def run_id(conn: psycopg.Connection) -> int:
    return db.start_run(conn, "src", "ds", "scheduled", Window(start=T0, end=_at(1)))


def _row(sid: int, known: float, value: float | None, **kw: object) -> db.Row:
    pub = kw.get("pub")
    assert pub is None or isinstance(pub, datetime)
    return (sid, D0, _at(known), value, pub, "raw/1")


def _load(conn: psycopg.Connection, run_id: int, rows: list[db.Row], **kw: bool) -> int:
    return db.load_observations(
        conn, rows, run_id=run_id, backfilled=kw.pop("backfilled", False), **kw
    )


def _latest(conn: psycopg.Connection) -> list[float | None]:
    return [
        r[0] for r in conn.execute("select value from observation_latest").fetchall()
    ]


def _as_of(
    conn: psycopg.Connection, ts: datetime, inc: bool = False
) -> list[float | None]:
    rows = conn.execute(
        "select value from observation_as_of(%s, %s)", (ts, inc)
    ).fetchall()
    return [r[0] for r in rows]


def test_migrate_twice_applies_nothing_second_time(scratch_url: str) -> None:
    with db.connect(scratch_url) as c:
        assert db.migrate(c) == []


def test_failing_migration_rolls_back_and_is_not_recorded(
    scratch_url: str, tmp_path: Path
) -> None:
    (tmp_path / "0001_bad.sql").write_text("create table leftover (a int); select 1/0;")
    with db.connect(scratch_url) as c:
        with pytest.raises(psycopg.Error):
            db.migrate(c, tmp_path)
        assert c.execute("select to_regclass('leftover')").fetchone() == (None,)
        assert c.execute(
            "select count(*) from schema_migration where name like '%bad%'"
        ).fetchone() == (0,)


def test_sync_series_returns_ids_and_refuses_to_relabel_history(
    conn: psycopg.Connection,
) -> None:
    first = db.sync_series(conn, _manifest("MW"), "ds")
    assert db.sync_series(conn, _manifest("MW"), "ds") == first
    with pytest.raises(ValueError, match="unit changed: add a new variable instead"):
        db.sync_series(conn, _manifest("kW"), "ds")
    with pytest.raises(ValueError, match="resolution changed: add a new variable"):
        db.sync_series(conn, _manifest(resolution="PT1H"), "ds")
    assert conn.execute("select unit, resolution from series").fetchall() == [
        ("MW", timedelta(minutes=15))
    ]


def test_sync_series_touches_only_the_dataset_being_run(
    conn: psycopg.Connection,
) -> None:
    m = _manifest()
    two = m.model_copy(update={"datasets": {**m.datasets, "other": m.datasets["ds"]}})
    assert list(db.sync_series(conn, two, "ds")) == [("ds", "CZ", "price")]
    assert conn.execute("select dataset from series").fetchall() == [("ds",)]


def test_same_value_later_known_at_writes_nothing(
    conn: psycopg.Connection, sid: int, run_id: int
) -> None:
    assert _load(conn, run_id, [_row(sid, 1, 1.0)]) == 1
    assert _load(conn, run_id, [_row(sid, 2, 1.0)]) == 0


def test_changing_values_write_rows_and_latest_wins(
    conn: psycopg.Connection, sid: int, run_id: int
) -> None:
    n = 0
    for k, v in [(1, 1.0), (2, 2.0), (3, 1.0)]:
        n += _load(conn, run_id, [_row(sid, k, v)])
    assert n == 3
    assert _latest(conn) == [1.0]


def test_identical_batch_twice_writes_nothing_and_does_not_raise(
    conn: psycopg.Connection, sid: int, run_id: int
) -> None:
    rows = [_row(sid, 1, 1.0)]
    assert _load(conn, run_id, rows) == 1
    assert _load(conn, run_id, rows) == 0


def test_none_is_a_value(conn: psycopg.Connection, sid: int, run_id: int) -> None:
    assert _load(conn, run_id, [_row(sid, 1, 1.0)]) == 1
    assert _load(conn, run_id, [_row(sid, 2, None)]) == 1
    assert _load(conn, run_id, [_row(sid, 3, None)]) == 0


def test_older_known_at_is_ignored(
    conn: psycopg.Connection, sid: int, run_id: int
) -> None:
    _load(conn, run_id, [_row(sid, 5, 1.0)])
    assert _load(conn, run_id, [_row(sid, 2, 9.0)]) == 0
    assert _latest(conn) == [1.0]


def test_batch_with_several_rows_for_one_key(
    conn: psycopg.Connection, sid: int, run_id: int
) -> None:
    rows = [_row(sid, 3, 1.0), _row(sid, 1, 1.0), _row(sid, 2, 2.0), _row(sid, 4, 1.0)]
    assert _load(conn, run_id, rows) == 3  # 1.0 @1, 2.0 @2, 1.0 @3; @4 is unchanged
    assert _latest(conn) == [1.0]


def test_reparse_overwrites_value_at_same_key(
    conn: psycopg.Connection, sid: int, run_id: int
) -> None:
    _load(conn, run_id, [_row(sid, 1, 1.0)])
    _load(conn, run_id, [_row(sid, 1, 7.0)], reparse=True)
    assert conn.execute("select count(*), min(value) from observation").fetchone() == (
        1,
        7.0,
    )


def test_as_of_returns_value_known_at_t(
    conn: psycopg.Connection, sid: int, run_id: int
) -> None:
    _load(conn, run_id, [_row(sid, 1, 1.0)])
    _load(conn, run_id, [_row(sid, 3, 2.0)])
    assert _as_of(conn, _at(0)) == []
    assert _as_of(conn, _at(2)) == [1.0]
    assert _as_of(conn, _at(3)) == [2.0]


def test_as_of_uses_source_published_at(
    conn: psycopg.Connection, sid: int, run_id: int
) -> None:
    _load(conn, run_id, [_row(sid, 5, 1.0, pub=_at(1))])
    assert _as_of(conn, _at(2)) == [1.0]


def test_as_of_hides_backfilled_unless_asked(
    conn: psycopg.Connection, sid: int, run_id: int
) -> None:
    _load(conn, run_id, [_row(sid, 10, 1.0)], backfilled=True)
    assert _as_of(conn, _at(2)) == []
    assert _as_of(conn, _at(2), True) == [1.0]
    assert _as_of(conn, _at(10)) == [1.0]


def test_backfilled_with_publication_time_follows_it(
    conn: psycopg.Connection, sid: int, run_id: int
) -> None:
    _load(conn, run_id, [_row(sid, 10, 1.0, pub=_at(1))], backfilled=True)
    assert _as_of(conn, _at(0), True) == []
    assert _as_of(conn, _at(2)) == [1.0]


def test_finish_run_records_outcome(conn: psycopg.Connection, run_id: int) -> None:
    db.finish_run(conn, run_id, "ok", 3, 2)
    row = conn.execute(
        "select outcome, rows_parsed, rows_inserted, error from ingest_run"
    ).fetchone()
    assert row == ("ok", 3, 2, None)


D1 = D0 + timedelta(hours=1)


def _rows(conn: psycopg.Connection, query: str) -> list[tuple[object, ...]]:
    return conn.execute(query).fetchall()


def test_concurrent_first_migrate_on_empty_database() -> None:
    for _ in range(3):
        with scratch_db() as url:
            errors = _migrate_in_two_threads(url)
            assert errors == []


def _migrate_in_two_threads(url: str) -> list[BaseException]:
    barrier = threading.Barrier(2)
    errors: list[BaseException] = []

    def work() -> None:
        try:
            with db.connect(url) as c:
                barrier.wait()
                db.migrate(c)
        except BaseException as e:
            errors.append(e)

    threads = [threading.Thread(target=work) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return errors


def test_as_of_gap_fill_never_overrides_real_knowledge(
    conn: psycopg.Connection, sid: int, run_id: int
) -> None:
    _load(conn, run_id, [_row(sid, 1, 1.0)])
    _load(conn, run_id, [_row(sid, 10, 2.0)], backfilled=True)
    assert _as_of(conn, _at(2), True) == [1.0]
    assert _as_of(conn, _at(2)) == [1.0]
    assert _as_of(conn, _at(10), True) == [2.0]


def test_as_of_backfilled_only_key_needs_opt_in_before_known_at(
    conn: psycopg.Connection, sid: int, run_id: int
) -> None:
    _load(conn, run_id, [_row(sid, 10, 5.0)], backfilled=True)
    assert _as_of(conn, _at(2)) == []
    assert _as_of(conn, _at(2), True) == [5.0]
    assert _as_of(conn, _at(10)) == [5.0]
    assert _as_of(conn, _at(10), True) == [5.0]


def test_as_of_tie_rule_greatest_known_at_among_visible(
    conn: psycopg.Connection, sid: int, run_id: int
) -> None:
    _load(conn, run_id, [_row(sid, 3, 1.0, pub=_at(2))])
    _load(conn, run_id, [_row(sid, 5, 2.0, pub=_at(1))])
    assert _as_of(conn, _at(2.5)) == [2.0]


def test_as_of_filtered_query_uses_primary_key_index(
    conn: psycopg.Connection, sid: int, run_id: int
) -> None:
    _load(conn, run_id, [_row(sid, 1, 1.0)])
    conn.execute("set enable_seqscan = off")
    plan = "\n".join(
        r[0]
        for r in conn.execute(
            "explain select * from observation_as_of(%s) where series_id = %s "
            "and delivery_start = %s",
            (_at(2), sid, D0),
        ).fetchall()
    )
    assert "observation_pkey" in plan or "Index" in plan, plan


def _two_by_two(conn: psycopg.Connection, run_id: int) -> tuple[int, int]:
    a = db.sync_series(conn, _manifest(), "ds")[("ds", "CZ", "price")]
    b = conn.execute(
        "insert into series (source, dataset, area, variable, unit, resolution) "
        "values ('src','ds','DE','price','MW','15 minutes') returning id"
    ).fetchone()
    assert b is not None
    return a, int(b[0])


def test_series_and_delivery_times_are_independent(
    conn: psycopg.Connection, run_id: int
) -> None:
    a, b = _two_by_two(conn, run_id)
    rows: list[db.Row] = []
    for s, d, v in [(a, D0, 1.0), (a, D1, 2.0), (b, D0, 3.0), (b, D1, 4.0)]:
        rows.append((s, d, _at(1), v, None, "r"))
    assert _load(conn, run_id, rows) == 4
    # same values later: nothing; one changed (b, D1): exactly one
    later: list[db.Row] = [
        (s, d, _at(2), v if (s, d) != (b, D1) else 9.0, None, "r")
        for s, d, _, v, _, _ in rows
    ]
    assert _load(conn, run_id, later) == 1
    assert _rows(
        conn,
        "select series_id, delivery_start, value from observation_latest order by 1, 2",
    ) == [(a, D0, 1.0), (a, D1, 2.0), (b, D0, 3.0), (b, D1, 9.0)]
    assert _rows(
        conn,
        "select series_id, delivery_start, value "
        "from observation_as_of('2026-01-01 01:30+00') order by 1, 2",
    ) == [(a, D0, 1.0), (a, D1, 2.0), (b, D0, 3.0), (b, D1, 4.0)]


def test_stored_rows_mixed_with_many_new_rows_in_one_batch(
    conn: psycopg.Connection, sid: int, run_id: int
) -> None:
    _load(conn, run_id, [_row(sid, 3, 2.0)])
    batch = [
        _row(sid, 4, 2.0),
        _row(sid, 5, 1.0),
        _row(sid, 6, 1.0),
        _row(sid, 7, 2.0),
        _row(sid, 2, 9.0),
        _row(sid, 3, 7.0),
    ]
    assert _load(conn, run_id, batch) == 2
    assert _rows(conn, "select known_at, value from observation order by known_at") == [
        (_at(3), 2.0),
        (_at(5), 1.0),
        (_at(7), 2.0),
    ]


def test_lock_dataset_serialises_one_dataset_only(scratch_url: str) -> None:
    with db.connect(scratch_url) as c1, db.connect(scratch_url) as c2:
        db.lock_dataset(c1, "src", "ds")

        def try_lock(conn: psycopg.Connection, src: str, ds: str) -> bool:
            key = db.dataset_lock_key(src, ds)
            row = conn.execute(
                "select pg_try_advisory_xact_lock(%s)", (key,)
            ).fetchone()
            assert row is not None
            conn.rollback()
            return bool(row[0])

        assert not try_lock(c2, "src", "ds")
        assert try_lock(c2, "src", "other")
        c1.commit()
        assert try_lock(c2, "src", "ds")


def test_conflicting_duplicate_primary_key_raises_before_writing(
    conn: psycopg.Connection, sid: int, run_id: int
) -> None:
    with pytest.raises(ValueError, match="duplicate"):
        _load(conn, run_id, [_row(sid, 1, 1.0), _row(sid, 1, 2.0)])
    assert _rows(conn, "select * from observation") == []
    assert _load(conn, run_id, [_row(sid, 1, 1.0), _row(sid, 1, 1.0)]) == 1


@pytest.mark.parametrize("field", [1, 2, 4])
def test_naive_datetime_raises(
    conn: psycopg.Connection, sid: int, run_id: int, field: int
) -> None:
    row = list(_row(sid, 1, 1.0, pub=_at(0)))
    row[field] = datetime(2026, 1, 1)  # noqa: DTZ001
    with pytest.raises(ValueError, match="naive"):
        _load(conn, run_id, [tuple(row)])  # type: ignore[list-item]
    assert _rows(conn, "select * from observation") == []


def test_as_of_gap_fill_closes_the_go_live_seam(
    conn: psycopg.Connection, sid: int, run_id: int
) -> None:
    # Go-live at hour 10: the first scheduled run loads its lookback (not backfilled).
    assert _load(conn, run_id, [_row(sid, 10, 1.0)]) == 1
    # A later backfill over those days finds the same value and inserts nothing.
    assert _load(conn, run_id, [_row(sid, 20, 1.0)], backfilled=True) == 0
    assert _as_of(conn, _at(2), True) == [1.0]
    assert _as_of(conn, _at(2)) == []  # strict point-in-time: unchanged


def test_as_of_gap_fill_closes_an_outage_seam_with_the_earliest_row(
    conn: psycopg.Connection, sid: int, run_id: int
) -> None:
    rows: list[db.Row] = [
        (sid, D0, _at(1), 1.0, None, "r"),  # known before the outage
        (sid, D1, _at(10), 3.0, None, "r"),  # first seen after the outage
        (sid, D1, _at(12), 4.0, None, "r"),  # revised later
    ]
    assert _load(conn, run_id, rows) == 3
    q = "select value from observation_as_of(%s, %s) order by delivery_start"
    assert [r[0] for r in conn.execute(q, (_at(5), True)).fetchall()] == [1.0, 3.0]
    assert [r[0] for r in conn.execute(q, (_at(5), False)).fetchall()] == [1.0]
    assert [r[0] for r in conn.execute(q, (_at(12), True)).fetchall()] == [1.0, 4.0]


def _staleness(conn: psycopg.Connection) -> list[tuple[object, ...]]:
    return _rows(
        conn,
        "select area, variable, age_seconds, target_seconds from series_staleness "
        "order by area",
    )


def test_series_staleness_one_row_per_series_with_age_and_target(
    conn: psycopg.Connection, run_id: int
) -> None:
    a, b = _two_by_two(conn, run_id)  # CZ from the manifest, DE without a freshness
    now = conn.execute("select now()").fetchone()
    assert now is not None
    known = now[0] - timedelta(hours=2)
    _load(conn, run_id, [(a, known, known, 1.0, None, "r")])
    _load(conn, run_id, [(b, D0, _at(0), 1.0, None, "r")])  # only rows months old
    (cz_area, _, cz_age, cz_target), (de_area, _, de_age, de_target) = _staleness(conn)
    assert (cz_area, cz_target) == ("CZ", 3600)
    assert abs(float(cz_age) - 7200) < 60  # type: ignore[arg-type]
    expected_de = (now[0] - _at(0)).total_seconds()
    assert (de_area, de_target) == ("DE", None)
    assert abs(float(de_age) - expected_de) < 60  # type: ignore[arg-type]


def test_series_staleness_target_follows_the_manifest(
    conn: psycopg.Connection,
) -> None:
    db.sync_series(conn, _manifest(freshness="PT1H"), "ds")
    db.sync_series(conn, _manifest(freshness="PT3H"), "ds")
    assert _staleness(conn) == [("CZ", "price", None, 10800)]


def test_series_staleness_age_is_null_without_rows(conn: psycopg.Connection) -> None:
    db.sync_series(conn, _manifest(), "ds")
    assert _staleness(conn) == [("CZ", "price", None, 3600)]


def test_a_run_closed_as_abandoned_that_finishes_after_all_keeps_its_real_outcome(
    conn: psycopg.Connection, run_id: int
) -> None:
    # A long run outside the cluster outlives the threshold: the next run closes it...
    conn.execute(
        "update ingest_run set started_at = clock_timestamp() - interval '1 hour' "
        "where id = %s",
        (run_id,),
    )
    later = db.start_run(conn, "src", "ds", "scheduled", Window(start=T0, end=_at(1)))
    row = conn.execute(
        "select outcome, error from ingest_run where id = %s", (run_id,)
    ).fetchone()
    assert row is not None and row[0] == "failed" and "abandoned" in row[1]
    # ...and when it finishes after all, its real outcome replaces the stamp.
    db.finish_run(conn, run_id, "ok", 3, 2)
    row = conn.execute(
        "select outcome, rows_parsed, rows_inserted, error from ingest_run "
        "where id = %s",
        (run_id,),
    ).fetchone()
    assert row == ("ok", 3, 2, None)
    assert later != run_id
