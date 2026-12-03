"""Command line: `ingest migrate | list | render-jobs | run | backfill | reparse |
lint-sources | check-scope | new-source | record | golden`.

Exit codes: 0 ok; 1 the run failed and a retry may help (fetch, database, anything
unexpected); 2 usage or configuration error; 3 the run failed on its input or setup
(validation, ParseError, a changed series unit or resolution, a missing source secret),
so a retry would fail the same way and the CronJob does not retry."""

import argparse
import logging
import os
import sys
import time
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Literal

import psycopg
import psycopg.conninfo

from ingest import db
from ingest.devtools import golden as golden_cmd
from ingest.devtools import record as record_cmd
from ingest.devtools import scaffold, scope
from ingest.devtools.fixtures import AuthoringError, FetchFailed
from ingest.devtools.jobs import render_jobs
from ingest.devtools.source_lint import lint_sources
from ingest.manifest import ManifestError
from ingest.rawstore import from_env
from ingest.registry import (
    DEFAULT_ROOT,
    LoadedSource,
    RegistryError,
    discover,
    load_source,
    source_ids,
)
from ingest.runner import RunResult, reparse_dataset, run_dataset, scheduled_window
from ingest.sdk import SourceClient, Window
from ingest.sdk.timeutil import local_midnight_utc

log = logging.getLogger("ingest.run")


class UsageError(Exception):
    pass


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ingest")
    p.add_argument("--sources", type=Path, default=DEFAULT_ROOT, help="sources root")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("migrate")
    sub.add_parser("list").add_argument("--all", action="store_true")
    sub.add_parser("render-jobs").add_argument("--all", action="store_true")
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
    cs.add_argument("--base", required=True, help="any git ref or commit to compare to")
    cs.add_argument(
        "--head", help="git ref of the change (default: HEAD plus uncommitted work)"
    )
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
    except (psycopg.OperationalError, db.ConnectError):
        # Never print the URL (it holds the password) or the driver's message.
        try:
            d = psycopg.conninfo.conninfo_to_dict(os.environ.get("DATABASE_URL", ""))
        except psycopg.Error:
            d = {}
        print(
            f"ingest: error: cannot reach the database (host={d.get('host')} "
            f"dbname={d.get('dbname')})",
            file=sys.stderr,
        )
        # A malformed URL is a usage error; an unreachable database may come back
        # (failover, restart), so a retry can help.
        return 1 if d else 2


def _dispatch(args: argparse.Namespace, now: Callable[[], datetime]) -> int:
    if args.command not in ("migrate", "check-scope") and not args.sources.is_dir():
        raise UsageError(f"sources directory {args.sources} not found")
    # `ingest list` and the scheduler filter on `enabled`; `ingest run` below
    # deliberately works on a disabled source, as an explicit operator command.
    if args.command == "list":
        for src in discover(args.sources).values():
            if src.manifest.enabled or args.all:
                for name, spec in src.manifest.datasets.items():
                    print(f"{src.manifest.id} {name} {spec.schedule}")
        return 0
    if args.command == "render-jobs":
        print(render_jobs(args.sources, args.all), end="")
        return 0
    if args.command == "lint-sources":
        violations = lint_sources(args.sources)
        print("\n".join(violations) or "sources: no violations")
        return 1 if violations else 0
    if args.command == "check-scope":
        return _check_scope(args.base, args.head, args.allow_shared)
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
    source = _find(args.sources, args.source, args.dataset)
    spec = source.manifest.datasets[args.dataset]
    try:
        raw = from_env(os.environ)
    except ValueError:  # botocore echoes the endpoint, which may hold credentials
        raise UsageError(
            "invalid S3 configuration; check AWS_ENDPOINT_URL_S3 (needs http:// or "
            "https://) and AWS_DEFAULT_REGION"
        ) from None
    if args.command != "run" and args.start > args.end:
        raise UsageError("--from must not be after --to")
    started = time.monotonic()
    with db.connect(url) as conn:
        if args.command == "reparse":
            lo, hi = (
                local_midnight_utc(args.start, "UTC"),
                local_midnight_utc(args.end + timedelta(days=1), "UTC"),
            )
            window = Window(start=lo, end=hi)
            result = reparse_dataset(source, args.dataset, lo, hi, raw=raw, conn=conn)
        else:
            if args.command == "run":
                window = scheduled_window(spec, now())
            else:
                tz = spec.timezone
                window = Window(
                    start=local_midnight_utc(args.start, tz),
                    end=local_midnight_utc(args.end + timedelta(days=1), tz),
                )
            kind: Literal["scheduled", "backfill"] = (
                "scheduled" if args.command == "run" else "backfill"
            )
            with SourceClient(source.manifest.http, now=now) as client:
                result = run_dataset(
                    source,
                    args.dataset,
                    window,
                    client=client,
                    raw=raw,
                    conn=conn,
                    kind=kind,
                    now=now,
                )
    _log(source, args, window, result, time.monotonic() - started)
    if result.outcome != "failed":
        return 0
    return 3 if result.deterministic else 1


def _check_scope(base: str, head: str | None, allow_shared: bool) -> int:
    try:
        return scope.check(base, head, allow_shared)
    except scope.ScopeError as e:
        raise UsageError(str(e)) from e


def _author(args: argparse.Namespace) -> int:
    try:
        if args.command == "new-source":
            print(scaffold.new_source(args.sources, args.id))
            return 0
        source = _find(args.sources, args.source, args.dataset)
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


def _find(root: Path, source: str, dataset: str) -> LoadedSource:
    """Load only the requested source: a broken neighbour must not stop its runs."""
    ids = source_ids(root)
    if source not in ids:
        raise UsageError(f"unknown source {source!r}; valid sources: {', '.join(ids)}")
    found = load_source(root, source)
    if dataset not in found.datasets:
        raise UsageError(
            f"unknown dataset {dataset!r} of {source}; "
            f"valid: {', '.join(found.datasets)}"
        )
    return found


def _log(
    source: LoadedSource,
    args: argparse.Namespace,
    window: Window,
    r: RunResult,
    seconds: float,
) -> None:
    # The first line of the reason; FetchError and the runner keep secrets out of it.
    error = f" error={r.error.splitlines()[0]}" if r.error else ""
    kind = "scheduled" if args.command == "run" else args.command
    if kind == "reparse":
        error = f" payloads_skipped={r.skipped}{error}"
    log.log(
        logging.ERROR if r.outcome == "failed" else logging.INFO,
        "run_id=%d source=%s dataset=%s kind=%s window=%s/%s outcome=%s "
        "rows_parsed=%d rows_inserted=%d duration=%.2fs%s",
        r.run_id, source.manifest.id, args.dataset, kind,
        window.start.isoformat(), window.end.isoformat(), r.outcome, r.rows_parsed,
        r.rows_inserted, seconds, error,
    )  # fmt: skip
