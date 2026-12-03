"""Postgres schema migration and append-only, bitemporal loading of observations."""

import hashlib
from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path

import psycopg

from ingest.manifest import Manifest
from ingest.sdk import Window

Row = tuple[int, datetime, datetime, float | None, datetime | None, str]

_MIGRATION_LOCK = 7_203_001  # arbitrary advisory-lock key shared by all migrators


def _default_migrations() -> Path:
    # Installed wheels carry the files as ingest/migrations (hatch force-include);
    # a source checkout keeps them in <repo>/db/migrations.
    packaged = Path(__file__).parent / "migrations"
    return (
        packaged
        if packaged.is_dir()
        else Path(__file__).parents[2] / "db" / "migrations"
    )


class SeriesChanged(ValueError):
    """A manifest changed a stored series' unit or resolution: deterministic."""


class ConnectError(Exception):
    """The database could not be reached; the message never quotes the URL."""


def connect(url: str) -> psycopg.Connection:
    try:
        return psycopg.connect(url, connect_timeout=10)
    except psycopg.Error:
        # libpq's message can quote the connection string, password included.
        raise ConnectError("cannot connect to the database") from None


def migrate(conn: psycopg.Connection, directory: Path | None = None) -> list[str]:
    """Apply unapplied `NNNN_name.sql` files in name order, one transaction each."""
    files = sorted((directory or _default_migrations()).glob("*.sql"))
    conn.commit()
    with conn.transaction():
        # The lock also serialises the bootstrap: `if not exists` races on the catalog.
        conn.execute("select pg_advisory_xact_lock(%s)", (_MIGRATION_LOCK,))
        conn.execute(
            "create table if not exists schema_migration "
            "(name text primary key, "
            "applied_at timestamptz not null default clock_timestamp())"
        )
    applied: list[str] = []
    for f in files:
        with conn.transaction():
            conn.execute("select pg_advisory_xact_lock(%s)", (_MIGRATION_LOCK,))
            if conn.execute(
                "select 1 from schema_migration where name = %s", (f.name,)
            ).fetchone():
                continue
            conn.execute(f.read_text(encoding="utf-8").encode())
            conn.execute("insert into schema_migration (name) values (%s)", (f.name,))
            applied.append(f.name)
    return applied


def dataset_lock_key(source: str, dataset: str) -> int:
    """Signed 64-bit key: the first 8 bytes of sha256("source\\0dataset")."""
    digest = hashlib.sha256(f"{source}\0{dataset}".encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def lock_dataset(conn: psycopg.Connection, source: str, dataset: str) -> None:
    """Take a transaction-scoped advisory lock so one dataset has one writer at a time.

    Scheduled, backfill and reparse jobs for the same dataset all call this at the
    start of their load transaction; the lock is released at commit or rollback.
    """
    conn.execute(
        "select pg_advisory_xact_lock(%s)", (dataset_lock_key(source, dataset),)
    )


def sync_series(
    conn: psycopg.Connection, manifest: Manifest, dataset: str
) -> dict[tuple[str, str, str], int]:
    """Ids of `dataset`'s series, creating new ones and keeping `freshness` current.

    Raises ValueError when the manifest changes the unit or resolution of a stored
    series: rewriting it would relabel every value already loaded. Freshness is only
    an alert target, so it follows the manifest.
    """
    ids: dict[tuple[str, str, str], int] = {}
    spec = manifest.datasets[dataset]
    for s in spec.series:
        key = (manifest.id, dataset, s.area, s.variable)
        conn.execute(
            "insert into series "
            "(source, dataset, area, variable, unit, resolution, freshness) "
            "values (%s, %s, %s, %s, %s, %s, %s) "
            "on conflict (source, dataset, area, variable) do update "
            "set freshness = excluded.freshness "
            "where series.freshness is distinct from excluded.freshness",
            (*key, s.unit, s.resolution, spec.freshness),
        )
        row = conn.execute(
            "select id, unit, resolution from series "
            "where source = %s and dataset = %s and area = %s and variable = %s",
            key,
        ).fetchone()
        assert row is not None
        for field, stored, declared in (
            ("unit", row[1], s.unit),
            ("resolution", row[2], s.resolution),
        ):
            if stored != declared:
                raise SeriesChanged(
                    f"{s.area}/{s.variable}: {field} changed: add a new variable "
                    f"instead (stored {stored}, manifest {declared})"
                )
        ids[(dataset, s.area, s.variable)] = row[0]
    return ids


# shortcut: time-based — 15 min exceeds the Job's activeDeadlineSeconds (600 s), so a
# cluster run older than this is dead; a longer run outside the cluster (a long local
# backfill) is closed early and corrected when it finishes; move to a lease/heartbeat
# column when runs can legitimately exceed it
ABANDONED_AFTER = timedelta(minutes=15)
ABANDONED = "abandoned: its process died before recording an outcome"


def start_run(
    conn: psycopg.Connection, source: str, dataset: str, kind: str, window: Window
) -> int:
    """Record a new run; first close the dataset's runs that died without an outcome.

    finish_run overwrites the stamp, so a run closed early still ends with its real
    outcome.
    """
    conn.execute(
        "update ingest_run set outcome = 'failed', error = %s, "
        "finished_at = clock_timestamp() where source = %s and dataset = %s "
        "and outcome is null and started_at < clock_timestamp() - %s",
        (ABANDONED, source, dataset, ABANDONED_AFTER),
    )
    row = conn.execute(
        "insert into ingest_run (source, dataset, kind, window_start, window_end) "
        "values (%s, %s, %s, %s, %s) returning id",
        (source, dataset, kind, window.start, window.end),
    ).fetchone()
    assert row is not None
    return int(row[0])


def delete_loaded_from(
    conn: psycopg.Connection, source: str, dataset: str, raw_refs: Sequence[str]
) -> int:
    """Delete the dataset's observation rows loaded from `raw_refs` (reparse only)."""
    cur = conn.execute(
        "delete from observation where raw_ref = any(%s) and series_id in "
        "(select id from series where source = %s and dataset = %s)",
        (list(raw_refs), source, dataset),
    )
    return cur.rowcount


def finish_run(
    conn: psycopg.Connection,
    run_id: int,
    outcome: str,
    rows_parsed: int,
    rows_inserted: int,
    error: str | None = None,
) -> None:
    conn.execute(
        "update ingest_run set outcome = %s, rows_parsed = %s, rows_inserted = %s, "
        "error = %s, finished_at = clock_timestamp() where id = %s",
        (outcome, rows_parsed, rows_inserted, error, run_id),
    )


# Staged rows are replayed per key in known_at order against the stored latest row
# (the oldest entry of `timeline`). A row is written only if its value differs from
# the entry just before it. Rows with a known_at at or before the stored latest are
# dropped: an out-of-order arrival must not change what "latest" means.
_INSERT_IF_CHANGED = """
with stored as (
    select distinct on (series_id, delivery_start)
           series_id, delivery_start, known_at, value
    from observation
    where (series_id, delivery_start) in (select series_id, delivery_start from stg)
    order by series_id, delivery_start, known_at desc
), fresh as (
    select distinct on (s.series_id, s.delivery_start, s.known_at) s.*
    from stg s
    left join stored o using (series_id, delivery_start)
    where o.known_at is null or s.known_at > o.known_at
    order by s.series_id, s.delivery_start, s.known_at
), timeline as (
    select series_id, delivery_start, known_at, value, false as is_new,
           null::timestamptz as source_published_at, null::text as raw_ref from stored
    union all
    select series_id, delivery_start, known_at, value, true,
           source_published_at, raw_ref
    from fresh
), steps as (
    select *, row_number() over w as n, lag(value) over w as prev
    from timeline
    window w as (partition by series_id, delivery_start order by known_at)
)
insert into observation
    (series_id, delivery_start, known_at, value, source_published_at,
     backfilled, raw_ref, run_id)
select series_id, delivery_start, known_at, value, source_published_at, %(backfilled)s,
       raw_ref, %(run_id)s
from steps
where is_new and (n = 1 or value is distinct from prev)
"""

_UPSERT = """
insert into observation
    (series_id, delivery_start, known_at, value, source_published_at,
     backfilled, raw_ref, run_id)
select distinct on (series_id, delivery_start, known_at)
       series_id, delivery_start, known_at, value, source_published_at, %(backfilled)s,
       raw_ref, %(run_id)s
from stg
order by series_id, delivery_start, known_at
on conflict (series_id, delivery_start, known_at) do update set
    value = excluded.value, source_published_at = excluded.source_published_at,
    raw_ref = excluded.raw_ref, run_id = excluded.run_id
"""


def load_observations(
    conn: psycopg.Connection,
    rows: Sequence[Row],
    *,
    run_id: int,
    backfilled: bool,
    reparse: bool = False,
) -> int:
    """Append changed observations (upsert when `reparse`); return rows written.

    Insert-if-changed is only correct with one writer per dataset at a time: callers
    must hold `lock_dataset`. Needs a connection that is not in autocommit mode.
    Raises ValueError, before writing, on naive datetimes or on two rows with the
    same primary key but different values (identical duplicates are collapsed).
    """
    seen: dict[tuple[int, datetime, datetime], float | None] = {}
    for sid, delivered, known, value, published, _ in rows:
        for t in (delivered, known, published):
            if t is not None and t.utcoffset() is None:
                raise ValueError(f"naive datetime in observation row: {t!r}")
        key = (sid, delivered, known)
        if key in seen and seen[key] != value:
            raise ValueError(f"duplicate primary key with different values: {key!r}")
        seen[key] = value
    conn.execute(
        "create temp table stg (series_id bigint, delivery_start timestamptz, "
        "known_at timestamptz, value double precision, "
        "source_published_at timestamptz, raw_ref text) on commit drop"
    )
    with conn.cursor() as cur:
        with cur.copy("copy stg from stdin") as copy:
            for r in rows:
                copy.write_row(r)
        cur.execute(
            _UPSERT if reparse else _INSERT_IF_CHANGED,
            {"backfilled": backfilled, "run_id": run_id},
        )
        written = cur.rowcount
    conn.execute("drop table stg")
    return written
