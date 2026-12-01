"""Command line: `ingest migrate | list | run | backfill | reparse`."""

import argparse
import logging
import os
import sys
import time
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from datetime import time as dtime
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

import psycopg
import psycopg.conninfo

from ingest import db
from ingest.devtools import golden as golden_cmd
from ingest.devtools import record as record_cmd
from ingest.devtools import scaffold, scope
from ingest.devtools.fixtures import AuthoringError, FetchFailed
from ingest.devtools.source_lint import lint_sources
from ingest.manifest import ManifestError
from ingest.rawstore import FsRawStore
from ingest.registry import LoadedSource, RegistryError, discover
from ingest.runner import RunResult, reparse_dataset, run_dataset, scheduled_window
from ingest.sdk import SourceClient, Window

log = logging.getLogger("ingest.run")


class UsageError(Exception):
    pass


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ingest")
    p.add_argument("--sources", type=Path, default=Path("sources"), help="sources root")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("migrate")
    sub.add_parser("list").add_argument("--all", action="store_true")
    for name in ("run", "backfill", "reparse"):
        c = sub.add_parser(name)
        c.add_argument("source")
        c.add_argument("dataset")
        if name != "run":
            c.add_argument(
                "--from", dest="start", type=date.fromisoformat, required=True
            )
            c.add_argument("--to", dest="end", type=date.fromisoformat, required=True)
    sub.add_parser("lint-sources")
    cs = sub.add_parser("check-scope")
    cs.add_argument("--base", required=True, help="git ref the branch is compared to")
    cs.add_argument("--allow-shared", action="store_true")
    sub.add_parser("new-source").add_argument("id")
    rec = sub.add_parser("record")
    rec.add_argument("source")
    rec.add_argument("dataset")
    rec.add_argument("--date", type=date.fromisoformat, required=True)
    rec.add_argument("--name", required=True)
    gold = sub.add_parser("golden")
    gold.add_argument("source")
    gold.add_argument("dataset")
    gold.add_argument("--name")
    return p


def _midnight(day: date, tz: str) -> datetime:
    return datetime.combine(day, dtime.min, tzinfo=ZoneInfo(tz)).astimezone(UTC)


def main(
    argv: Sequence[str] | None = None, *, now: Callable[[], datetime] | None = None
) -> int:
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(message)s")
    try:
        args = _parser().parse_args(argv)
    except SystemExit as e:
        return int(e.code or 0)
    try:
        return _dispatch(args, now or (lambda: datetime.now(UTC)))
    except (UsageError, RegistryError, ManifestError) as e:
        print(f"ingest: error: {e}", file=sys.stderr)
        return 2
    except psycopg.OperationalError:
        # Never print the URL (it holds the password) or the driver's message.
        d = psycopg.conninfo.conninfo_to_dict(os.environ.get("DATABASE_URL", ""))
        print(
            f"ingest: error: cannot reach the database (host={d.get('host')} "
            f"dbname={d.get('dbname')})",
            file=sys.stderr,
        )
        return 2


def _dispatch(args: argparse.Namespace, now: Callable[[], datetime]) -> int:
    # `ingest list` and the scheduler filter on `enabled`; `ingest run` below
    # deliberately works on a disabled source, as an explicit operator command.
    if args.command == "list":
        for src in discover(args.sources).values():
            if src.manifest.enabled or args.all:
                for name, spec in src.manifest.datasets.items():
                    print(f"{src.manifest.id} {name} {spec.schedule}")
        return 0
    if args.command == "lint-sources":
        violations = lint_sources(args.sources)
        print("\n".join(violations) or "sources: no violations")
        return 1 if violations else 0
    if args.command == "check-scope":
        return _check_scope(args.base, args.allow_shared)
    if args.command in ("new-source", "record", "golden"):
        return _author(args)
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise UsageError("DATABASE_URL is not set")
    if args.command == "migrate":
        with db.connect(url) as conn:
            for name in db.migrate(conn):
                print(f"applied {name}")
        return 0
    source = _find(discover(args.sources), args.source, args.dataset)
    spec = source.manifest.datasets[args.dataset]
    raw = FsRawStore(Path(os.environ.get("INGEST_RAW_DIR", "var/raw")))
    if args.command != "run" and args.start > args.end:
        raise UsageError("--from must not be after --to")
    started = time.monotonic()
    with db.connect(url) as conn:
        if args.command == "reparse":
            lo, hi = (
                _midnight(args.start, "UTC"),
                _midnight(args.end + timedelta(days=1), "UTC"),
            )
            window = Window(start=lo, end=hi)
            result = reparse_dataset(source, args.dataset, lo, hi, raw=raw, conn=conn)
        else:
            if args.command == "run":
                window = scheduled_window(spec, now())
            else:
                tz = spec.timezone
                window = Window(
                    start=_midnight(args.start, tz),
                    end=_midnight(args.end + timedelta(days=1), tz),
                )
            kind: Literal["scheduled", "backfill"] = (
                "scheduled" if args.command == "run" else "backfill"
            )
            with SourceClient(source.manifest.http) as client:
                result = run_dataset(
                    source,
                    args.dataset,
                    window,
                    client=client,
                    raw=raw,
                    conn=conn,
                    kind=kind,
                )
    _log(source, args, window, result, time.monotonic() - started)
    return 1 if result.outcome == "failed" else 0


def _check_scope(base: str, allow_shared: bool) -> int:
    try:
        changed = scope.changed_paths(base)
    except AuthoringError as e:
        raise UsageError(str(e)) from e
    kind = scope.classify(changed)
    print(f"scope: {kind} change ({len(changed)} files)")
    if kind == "source" or allow_shared:
        return 0
    outside = scope.out_of_scope(changed)
    if outside:
        print("A source change may touch only sources/<id>/. Out of scope:")
        print("\n".join(f"  {p}" for p in outside))
    else:
        touched = ", ".join(sorted(scope.sources_touched(changed)))
        print(f"One pull request, one source; this one touches: {touched}")
    print("If this is a deliberate shared-code change, add the pull request label")
    print("`shared-change` (it also needs the integration tests).")
    return 1


def _author(args: argparse.Namespace) -> int:
    try:
        if args.command == "new-source":
            print(scaffold.new_source(args.sources, args.id))
            return 0
        source = _find(discover(args.sources), args.source, args.dataset)
        if args.command == "golden":
            print(golden_cmd.golden(source, args.dataset, args.name))
            return 0
        with SourceClient(source.manifest.http) as client:
            names = record_cmd.record(
                source, args.dataset, args.date, args.name, client
            )
        print(f"Wrote fixtures: {', '.join(names)}")
        print(f"Next: ingest golden {args.source} {args.dataset}")
        return 0
    except FetchFailed as e:
        print(f"ingest: error: {e}", file=sys.stderr)
        return 1
    except AuthoringError as e:
        raise UsageError(str(e)) from e


def _find(found: dict[str, LoadedSource], source: str, dataset: str) -> LoadedSource:
    if source not in found:
        raise UsageError(
            f"unknown source {source!r}; valid sources: {', '.join(found)}"
        )
    names = found[source].datasets
    if dataset not in names:
        raise UsageError(
            f"unknown dataset {dataset!r} of {source}; valid: {', '.join(names)}"
        )
    return found[source]


def _log(
    source: LoadedSource,
    args: argparse.Namespace,
    window: Window,
    r: RunResult,
    seconds: float,
) -> None:
    # Only the exception class of an error: messages can echo payload content.
    error = f" error={r.error.split(':')[0]}" if r.error else ""
    kind = "scheduled" if args.command == "run" else args.command
    log.log(
        logging.ERROR if r.outcome == "failed" else logging.INFO,
        "source=%s dataset=%s kind=%s window=%s/%s outcome=%s rows_parsed=%d "
        "rows_inserted=%d duration=%.2fs%s",
        source.manifest.id, args.dataset, kind,
        window.start.isoformat(), window.end.isoformat(), r.outcome, r.rows_parsed,
        r.rows_inserted, seconds, error,
    )  # fmt: skip
