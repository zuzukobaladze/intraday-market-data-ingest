"""One run of one dataset: fetch, store raw, parse, validate, load, record."""

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

import psycopg

from ingest import db
from ingest.manifest import DatasetSpec
from ingest.rawstore import RawStore
from ingest.registry import LoadedSource
from ingest.sdk import RawPayload, SourceClient, Window
from ingest.validate import ValidationFailed, validate

_MAX_ERROR = 2000

# (payload, raw reference, backfilled flag for its rows)
_Item = tuple[RawPayload, str, bool]
# (area, variable, delivery_start, known_at, value, source_published_at, raw_ref)
_Parsed = tuple[str, str, datetime, datetime, float | None, datetime | None, str]


@dataclass(frozen=True)
class RunResult:
    outcome: Literal["ok", "empty", "failed"]
    rows_parsed: int
    rows_inserted: int
    error: str | None


def scheduled_window(spec: DatasetSpec, now: datetime) -> Window:
    return Window(start=now - spec.lookback, end=now + spec.lookahead)


def run_dataset(
    source: LoadedSource,
    dataset_id: str,
    window: Window,
    *,
    client: SourceClient,
    raw: RawStore,
    conn: psycopg.Connection,
    kind: Literal["scheduled", "backfill"],
) -> RunResult:
    def collect(run_id: int) -> list[_Item]:
        # Each payload is stored as it arrives, so a later failure never loses one.
        items: list[_Item] = []
        for seq, p in enumerate(source.datasets[dataset_id].fetch(window, client)):
            ref = raw.put(source.manifest.id, dataset_id, run_id, seq, p)
            items.append((p, ref, kind == "backfill"))
        return items

    return _run(source, dataset_id, kind, window, collect, reparse=False, conn=conn)


def reparse_dataset(
    source: LoadedSource,
    dataset_id: str,
    fetched_from: datetime,
    fetched_to: datetime,
    *,
    raw: RawStore,
    conn: psycopg.Connection,
) -> RunResult:
    def collect(run_id: int) -> list[_Item]:
        kinds: dict[int, bool] = {}
        items: list[_Item] = []
        for ref, p in raw.list(
            source.manifest.id, dataset_id, fetched_from, fetched_to
        ):
            # The reference's file name starts with "{run_id}-{seq}".
            original = int(ref.rsplit("/", 1)[-1].split("-", 1)[0])
            if original not in kinds:
                kinds[original] = db.run_kind(conn, original) == "backfill"
            items.append((p, ref, kinds[original]))
        return items

    window = Window(start=fetched_from, end=fetched_to)
    return _run(source, dataset_id, "reparse", window, collect, reparse=True, conn=conn)


def _run(
    source: LoadedSource,
    dataset_id: str,
    kind: str,
    window: Window,
    collect: Callable[[int], list[_Item]],
    *,
    reparse: bool,
    conn: psycopg.Connection,
) -> RunResult:
    # Committed alone, so a crashed run still leaves a record and a run id for raw keys.
    # An interrupted run (KeyboardInterrupt/SystemExit, or a database too broken to
    # record the failure) keeps its ingest_run row with no outcome; such rows are how
    # a crashed run is detected.
    run_id = db.start_run(conn, source.manifest.id, dataset_id, kind, window)
    conn.commit()
    try:
        items = collect(run_id)
        rows = _parse_all(source, dataset_id, items)
        parsed = sum(len(r) for r in rows.values())
        inserted = 0
        # One transaction: nothing is visible unless the run is recorded with it.
        db.lock_dataset(conn, source.manifest.id, dataset_id)
        ids = db.sync_series(conn, source.manifest)
        for backfilled, group in rows.items():
            staged: list[db.Row] = [
                (ids[(dataset_id, a, v)], d, k, x, pub, ref)
                for a, v, d, k, x, pub, ref in group
            ]
            inserted += db.load_observations(
                conn, staged, run_id=run_id, backfilled=backfilled, reparse=reparse
            )
        outcome: Literal["ok", "empty"] = "ok" if parsed else "empty"
        db.finish_run(conn, run_id, outcome, parsed, inserted)
        conn.commit()
        return RunResult(outcome, parsed, inserted, None)
    except Exception as e:
        conn.rollback()
        # Postgres rejects NUL in text, which would make the failure unrecordable.
        error = f"{type(e).__name__}: {e}".replace("\x00", "")[:_MAX_ERROR]
        db.finish_run(conn, run_id, "failed", 0, 0, error)
        conn.commit()
        return RunResult("failed", 0, 0, error)


def _parse_all(
    source: LoadedSource, dataset_id: str, items: list[_Item]
) -> dict[bool, list[_Parsed]]:
    """Validated rows of every payload, grouped by their `backfilled` flag."""
    spec = source.manifest.datasets[dataset_id]
    rows: dict[bool, list[_Parsed]] = defaultdict(list)
    seen: set[tuple[str, str, datetime, datetime]] = set()
    clashes: list[str] = []
    for payload, ref, backfilled in items:
        try:
            valid = validate(source.datasets[dataset_id].parse(payload), spec)
        except ValidationFailed as e:
            raise ValidationFailed([f"{ref}: {r}" for r in e.reasons]) from e
        for o in valid:
            key = (o.area, o.variable, o.delivery_start, payload.fetched_at)
            if key in seen:
                clashes.append(
                    f"{o.area}/{o.variable} at {o.delivery_start.isoformat()}: "
                    f"duplicate with the same known_at "
                    f"{payload.fetched_at.isoformat()} ({ref})"
                )
            seen.add(key)
            rows[backfilled].append(
                (
                    o.area,
                    o.variable,
                    o.delivery_start,
                    payload.fetched_at,
                    o.value,
                    o.source_published_at,
                    ref,
                )
            )
    if clashes:
        raise ValidationFailed(clashes)
    return rows
