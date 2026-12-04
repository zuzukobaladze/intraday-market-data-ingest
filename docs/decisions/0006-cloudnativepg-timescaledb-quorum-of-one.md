# 6. CloudNativePG, TimescaleDB open-source edition, and a quorum of one

## Context

The database must survive the loss of one worker node, also during a load, without
losing or duplicating a row and without manual repair (design, goal 4). The
`observation` table grows with every period of every series, and queries are mostly
by series and time range. Everything must run on a laptop within about 8 GB.

Alternatives:

- **A custom PostgreSQL image with TimescaleDB built in.** Rejected: the operator can
  mount the extension as its own image, so the operand image stays the stock one
  (design, 7.4). A custom image was the fallback if mounting failed on arm64; it did not
  fail.
- **Plain PostgreSQL with native partitioning.** The fallback named in the design (11),
  with the same schema. Not needed: TimescaleDB worked on arm64, in the development
  container and in the cluster.
- **Compression and continuous aggregates**, which are not in the open-source edition
  (design, 7.4). Not needed; only hypertables are used.
- **Asynchronous replication.** No file records why it was rejected. Derived from goal
  4: a promoted replica could lack the last committed load, which is lost data.
- **Two synchronous replicas (`number: 2`).** Never compared. With three instances it
  would make every commit wait for both replicas, so losing one replica would stop
  writes.

No file in the repository records why CloudNativePG was chosen over another way to run
replicated PostgreSQL on Kubernetes.

## Decision

[`deploy/terraform/platform/database.tf`](../../deploy/terraform/platform/database.tf):

- A CloudNativePG `Cluster` of three instances, one per worker (required
  anti-affinity). The operator runs two replicas that never share a node, so failover
  does not depend on the node the operator runs on
  ([`main.tf`](../../deploy/terraform/platform/main.tf)).
- Synchronous replication `method: any, number: 1`, with `failoverQuorum: true`: a commit
  waits for one of the two replicas, and only a replica certain to hold every
  synchronous commit is promoted.
- TimescaleDB open-source edition, mounted by the operator from the `timescaledb-oss`
  extension image. The extension is created at bootstrap as superuser, so the migrations
  run as the non-superuser owner. The same TimescaleDB version runs in `make db` and CI.
- `observation` is a hypertable on `delivery_start` with 30-day chunks, and nothing more
  ([`0001_init.sql`](../../db/migrations/0001_init.sql)).
- The SQL exporter has its own read-only role, declared in the `Cluster`, and reads
  through the replicas-only service.

Evidence: the primary's worker was stopped during an open load transaction, three
rounds; a new primary served after 57, 51 and 61 s, the interrupted run left 0 rows,
and nothing was lost or duplicated ([chaos record](../evidence/chaos-2026-12-03.txt)).

## What it costs

- Each commit waits for a replica. Three instances survive one loss, not two.
- A Job's retries run out before a failover finishes. A scheduled run heals at its next
  schedule.
- No backups: no WAL archive, no base backups (README, Production gap).
- Jobs and migrations use the owner role; only the exporter has its own role.
- No retention and no compression: the open-source edition is used for partitioning
  only, and nothing drops old chunks, so the table grows without bound.
- Volumes are node-local on `kind`, 1 GiB each, with WAL bounded to fit.

See [known limits](../known-limits.md) (Platform).

## When to revisit

- Data volume makes storage or scans expensive: compression and retention policies need
  TimescaleDB's Community edition under the Timescale licence (design, 7.4; comment in
  `0001_init.sql`); dropping old chunks by hand works in the open-source edition.
- Before production: backups to object storage, separate roles for jobs, migrations and
  readers, real storage.
- A second node loss must be survived: five instances, or another layout.
