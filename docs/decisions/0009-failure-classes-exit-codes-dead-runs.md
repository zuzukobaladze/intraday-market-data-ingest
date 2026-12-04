# 9. Failure classes, exit codes, and closing dead runs by age

## Context

A run can end in several ways, and each needs a different reaction. "Nothing published
yet" is normal. A timeout or a database failover may pass on a retry. A value outside
its bounds or an error document fails the same way every time, and retrying it fetches
from the provider again for nothing. And a run whose pod dies records no outcome at
all.

Alternatives:

- **Retry every failure.** Rejected: a deterministic failure (validation, parse) would
  fetch the same data from the provider again on each retry (comment in
  `cronjobs.yaml`).
- **Close an outcome-less run when another run holds the dataset lock.** Rejected: the
  lock is taken only for the load transaction, and fetch and storage run without it
  (`_run` in `runner.py`), so two live runs can overlap and a live run would be closed.
- **A lease or heartbeat column for live runs.** Not built; it is the upgrade named in
  the `shortcut:` comment in `db.py`.

## Decision

**Outcomes** ([`src/ingest/runner.py`](../../src/ingest/runner.py)), stored in
`ingest_run`:

- `ok`: rows parsed (zero inserted is still `ok`).
- `empty`: `parse` returned nothing, meaning "not published yet". A manifest may declare
  a 4xx status with a fixed body as "not published" (`http.not_published_status`).
- `failed`: anything else. Raw payloads already stored are kept; nothing is loaded.

**Exit codes** ([`src/ingest/cli.py`](../../src/ingest/cli.py)):

| Code | Meaning | What the CronJob does |
|---|---|---|
| 0 | `ok` or `empty` | nothing |
| 1 | failed, a retry may help: fetch error, database unreachable, anything unexpected | retries, `backoffLimit: 2` |
| 2 | usage or configuration error, such as a malformed database URL | retries, although a retry does not fix it |
| 3 | failed on input or setup: validation, `ParseError`, a changed unit or resolution, a missing source secret | `podFailurePolicy` fails the Job at once |

The `FailJob` rule on exit code 3 is in
[`cronjobs.yaml`](../../deploy/chart/ingest/templates/cronjobs.yaml). The client
retries transport errors, 429 and 5xx itself, four attempts with backoff, before it
raises ([`src/ingest/sdk/http.py`](../../src/ingest/sdk/http.py)).

**Dead runs** (`start_run` in [`src/ingest/db.py`](../../src/ingest/db.py)): when a run
starts, other runs of the same dataset that have no outcome and started more than
15 minutes ago are marked `failed` with the reason "abandoned". 15 minutes exceeds the
Job's `activeDeadlineSeconds` of 600 s, so such a run in the cluster is dead. If a run
closed this way does finish, its real outcome overwrites the mark.

Evidence: [rejected row 13](../evidence/rejected/13-bounds-at-run-time.txt), a value
outside its bounds: exit code 3, nothing loaded.

## What it costs

- An undeclared 4xx raises `FetchError`, which is not deterministic: exit 1, and the Job
  retries it twice, although it will not change.
- A Job's retries run out before a database failover finishes; the next schedule heals
  it.
- A dead run stays open until the next run of its dataset, and at least 15 minutes. A
  run outside the cluster that takes longer, such as a long local backfill, is closed
  early and corrected when it finishes.
- A "nothing yet" answer with an empty body cannot be declared (SMARD's 404 is one); it
  fails the run ([known limits](../known-limits.md), Platform, Harness, Data).

## When to revisit

- Runs can legitimately exceed 15 minutes: add the lease or heartbeat column.
- A provider answers "nothing yet" with an empty body or 204 and cannot be avoided: a
  rule of its own in the manifest.
- Failover time or retry timing changes: match `backoffLimit` and its backoff to the
  measured failover.
