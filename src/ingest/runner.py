"""One run of one dataset: fetch, store raw, parse, validate, load, record."""

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

import psycopg

from ingest import db
from ingest.manifest import DatasetSpec
from ingest.rawstore import RawStore
from ingest.registry import LoadedSource
from ingest.sdk import ParseError, RawPayload, SourceClient, Window
from ingest.sdk.http import MissingSecret
from ingest.validate import ValidationFailed, validate

_MAX_ERROR = 2000

# (payload, raw reference, backfilled flag for its rows)
_Item = tuple[RawPayload, str, bool]
# (area, variable, delivery_start, known_at, value, source_published_at, raw_ref)
_Parsed = tuple[str, str, datetime, datetime, float | None, datetime | None, str]


@dataclass(frozen=True)
class RunResult:
    run_id: int
    outcome: Literal["ok", "empty", "failed"]
    rows_parsed: int
    rows_inserted: int
    error: str | None
    skipped: int = 0  # reparse: stored payloads whose parse raised ParseError
    # Failed on its input or setup (validation, ParseError, a changed series unit or
    # resolution, a missing source secret): a retry would fail the same way.
    deterministic: bool = False


def _utc_now() -> datetime:
    return datetime.now(UTC)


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
    now: Callable[[], datetime] = _utc_now,
) -> RunResult:
    def collect(run_id: int) -> list[_Item]:
        # Each payload is stored as it arrives, so a later failure never loses one.
        items: list[_Item] = []
        started = now()
        for seq, p in enumerate(source.datasets[dataset_id].fetch(window, client)):
            # known_at comes from fetched_at: one set by source code (or a skewed
            # clock) must never be stored, not even as raw for a later reparse.
            checked = now()
            if not started <= p.fetched_at <= checked:
                raise ValidationFailed(
                    [
                        f"payload {seq}: fetched_at {p.fetched_at.isoformat()} is "
                        f"outside this run ({started.isoformat()} to "
                        f"{checked.isoformat()}); payloads must come from the client "
                        "(client.get, client.post or client.local_payload)"
                    ]
                )
            ref = raw.put(source.manifest.id, dataset_id, run_id, seq, p, kind=kind)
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
    # shortcut: holds the whole range in memory and upserts every row of every
    # payload (no insert-if-changed); fine for days of data, upgrade to streaming in
    # batches with insert-if-changed before reparsing months.
    def collect(run_id: int) -> list[_Item]:
        # The run kind comes from the raw sidecar, so a rebuilt database replays too.
        return [
            (p, ref, kind == "backfill")
            for ref, p, kind in raw.list(
                source.manifest.id, dataset_id, fetched_from, fetched_to
            )
        ]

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
    # An interrupted run (KeyboardInterrupt/SystemExit, a killed pod, or a database too
    # broken to record the failure) keeps its ingest_run row with no outcome until the
    # next run of the dataset closes it as failed (abandoned; db.start_run).
    run_id = db.start_run(conn, source.manifest.id, dataset_id, kind, window)
    conn.commit()
    skipped: list[str] = []  # filled by _parse_all, so a failed run reports it too
    try:
        items = collect(run_id)
        rows, refs = _parse_all(
            source, dataset_id, items, skip_errors=reparse, skipped=skipped
        )
        parsed = sum(len(r) for r in rows.values())
        inserted = 0
        # One transaction: nothing is visible unless the run is recorded with it.
        db.lock_dataset(conn, source.manifest.id, dataset_id)
        ids = db.sync_series(conn, source.manifest, dataset_id)
        if reparse:
            # Rows the fixed parser no longer emits must go, not linger beside the new.
            db.delete_loaded_from(conn, source.manifest.id, dataset_id, refs)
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
        return RunResult(run_id, outcome, parsed, inserted, None, len(skipped))
    except Exception as e:
        conn.rollback()
        # Postgres rejects NUL in text, which would make the failure unrecordable.
        error = f"{type(e).__name__}: {e}".replace("\x00", "")[:_MAX_ERROR]
        db.finish_run(conn, run_id, "failed", 0, 0, error)
        conn.commit()
        deterministic = isinstance(
            e, ParseError | ValidationFailed | db.SeriesChanged | MissingSecret
        )
        return RunResult(run_id, "failed", 0, 0, error, len(skipped), deterministic)


def _parse_all(
    source: LoadedSource,
    dataset_id: str,
    items: list[_Item],
    *,
    skip_errors: bool,
    skipped: list[str],
) -> tuple[dict[bool, list[_Parsed]], list[str]]:
    """Validated rows of every payload, grouped by their `backfilled` flag, and the
    references of the payloads parsed. With `skip_errors` (reparse), a payload whose
    parse raises ParseError (a stored error document) is skipped (its reference is
    added to `skipped`), unless all are."""
    spec = source.manifest.datasets[dataset_id]
    rows: dict[bool, list[_Parsed]] = defaultdict(list)
    refs: list[str] = []
    last_error: ParseError | None = None
    seen: set[tuple[str, str, datetime, datetime]] = set()
    clashes: list[str] = []
    for payload, ref, backfilled in items:
        try:
            observations = list(source.datasets[dataset_id].parse(payload))
        except ParseError as e:
            if not skip_errors:
                raise
            last_error = e
            skipped.append(ref)
            continue
        try:
            valid = validate(observations, spec, payload.fetched_at)
        except ValidationFailed as e:
            raise ValidationFailed([f"{ref}: {r}" for r in e.reasons]) from e
        refs.append(ref)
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
    if items and not refs:
        raise ParseError(f"all {len(items)} payloads raised ParseError: {last_error}")
    return rows, refs
