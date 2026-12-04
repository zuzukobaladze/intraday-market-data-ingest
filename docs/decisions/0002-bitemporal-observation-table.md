# 2. One narrow bitemporal table, and the as-of function

## Context

The likely reader runs intraday algorithmic trading. A backtest must see only what was
known at a given moment, so every value needs two times: the delivery period it is for,
and when it became known. Providers revise values (ČEPS's price estimate, SMARD's
weekly files), so one delivery period can have several values over time. New sources
must not need a schema change (design, goal 1).

Alternatives:

- **One table, or one set of columns, per source.** Rejected: every new source would
  need a migration, which is shared work.
- **`known_at` as the load time.** Rejected: a reparse would then give old payloads a new
  time. With the fetch time, a reparse keeps the original `known_at` (design, 7.3).
- **Overwrite a period's value when it is revised.** Rejected: it loses what was known
  before the revision, which is what a backtest asks for.

## Decision

One narrow, time-partitioned table `observation`
([`db/migrations/0001_init.sql`](../../db/migrations/0001_init.sql)): series,
`delivery_start`, `known_at`, value (nullable), `source_published_at` (nullable),
`backfilled`, `raw_ref`, `run_id`. Key: (series, `delivery_start`, `known_at`). It is a
TimescaleDB hypertable on `delivery_start` with 30-day chunks. A revision is a new row
with a later `known_at`; the old row stays.

`known_at` is the payload's `fetched_at`, stamped by the SDK client when the response
arrives ([`src/ingest/sdk/http.py`](../../src/ingest/sdk/http.py)). The runner rejects a
payload whose `fetched_at` is outside the run
([`src/ingest/runner.py`](../../src/ingest/runner.py)), so source code cannot set it
outside the run.
`source_published_at` is filled only when a provider states it. No current source does.

`observation_latest` is a view of the newest row per period.
`observation_as_of(ts, include_backfilled)` is a function, last defined in
[`0003_as_of_earliest_gap_fill.sql`](../../db/migrations/0003_as_of_earliest_gap_fill.sql):

- A row is visible when `coalesce(source_published_at, known_at) <= ts`.
- **Tie rule:** of the visible rows of one period, the one with the greatest `known_at`
  wins, also when an earlier fetch carried a later publication time. The newest fetch is
  the system's latest view of the source.
- **Gap-fill** (`include_backfilled = true`): a period with no visible row is filled with
  its earliest-known row that has no publication time, flagged `backfilled` or not. It
  closes the holes at go-live and after an outage, where a scheduled run loaded the
  lookback with `known_at = now`. It is for research only and is not point-in-time safe;
  the SQL comment says so.

The gap-fill changed twice: in 0001 a later backfill could replace a value that was
really known (look-ahead); 0002 used backfilled rows only for gaps, which left permanent
holes at those seams; 0003 is above. The parameter name is kept from 0001.

## What it costs

- `as-of` means "known to this system at `ts`", not "publicly known at `ts`". The
  difference is the polling delay plus any outage.
- Strict as-of hides history loaded later by a backfill. A backtest over such a period
  must opt in, and then accepts values that were not known at `ts`.
- A query without a filter on series or time scans the whole table.
- A series' unit or resolution cannot change once loaded; a new variable is needed. A key
  that disappears from a later response is not treated as withdrawn. Event-shaped data,
  such as outages, does not fit one value per period ([known limits](../known-limits.md),
  Data).

## When to revisit

- **Open question, with a recommendation:** the tie rule, and whether gap-fill should
  return the earliest known row. Both are built as above. Recommendation: keep both until
  a source states publication times, because only then does the tie rule change a result
  ([README, Open decisions](../../README.md#open-decisions)).
- A source states publication times. Then the tie rule starts to matter, and the
  question "publicly known" or "known to us" needs an answer.
- Event-shaped data is needed: a second contract and table, as shared work.
