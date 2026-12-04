# 3. Insert-if-changed, and reparse

## Context

Every run fetches its whole window again: the manifest's lookback (two hours to ten days
in the current sources), and for some datasets a lookahead of a day. That is how a later
run fills what a failed or skipped run missed. Most of what a run fetches was already
loaded. And a parser bug found later must be fixable for data already loaded.

Alternatives for loading:

- **Store every fetched row.** Rejected: runs would not be idempotent. Each run would
  add a copy of its whole window (design, 7.2).
- **Keep only the latest value per period.** Rejected: it loses what was known before a
  revision ([record 2](0002-bitemporal-observation-table.md)).

Alternative for fixing a parser: **fetch the days again.** Rejected: the new rows would
carry today's `known_at`, so the history of what was known would be wrong. Raw payloads
are kept so that they can be parsed again with their original `known_at` (design, 7.3).

## Decision

**Insert-if-changed** (`_INSERT_IF_CHANGED` in [`src/ingest/db.py`](../../src/ingest/db.py)).
A row is inserted only if its value differs from the latest stored value for the same
series and delivery period. The comparison is with the latest row, not any earlier one,
so A, B, A stores three rows. Null counts as a value (`is distinct from`). A row whose
`known_at` is at or before the stored latest is dropped, so an out-of-order arrival
cannot change what "latest" means. Only the value is compared; a later fetch with the
same value and another publication time is not stored. The caller must hold the
dataset lock, which the runner takes at the start of its load transaction.

**Reparse** (`ingest reparse <source> <dataset> --from --to`, `reparse_dataset` in
[`src/ingest/runner.py`](../../src/ingest/runner.py)). It reads the stored payloads
fetched in that range, parses them with today's parser, and in one transaction:

- deletes the rows that were loaded from those payloads, so rows the fixed parser no
  longer emits do not stay beside the new ones;
- writes every parsed row again with its original `known_at` (an upsert, not
  insert-if-changed);
- takes the `backfilled` flag from the payload's stored metadata, so a reparse needs no
  database history;
- skips a payload whose parse raises `ParseError` (a stored error document), and fails
  if all do.

It is recorded as an `ingest_run` row of kind `reparse`.

## What it costs

- Insert-if-changed is correct only with one writer per dataset. The advisory lock
  covers the load step; every run kind takes it.
- After a reparse the table can hold consecutive rows with the same value, because
  reparse writes every row. `rows_inserted` for a reparse counts every row written.
- Reparse keeps the rows of a payload that the old parser accepted and the fixed parser
  rejects. It also loads payloads of runs that died after storing raw. It holds the
  whole range in memory: fine for days, not for months (a `shortcut:` comment in the
  code).
- A change of publication time alone is never stored.

See [known limits](../known-limits.md) (Data).

## When to revisit

- A reparse over months is needed: stream in batches and use insert-if-changed.
- A provider states publication times and changes them without changing values.
- Several writers per dataset are wanted, for example a parallel backfill: the lock
  makes them wait.
