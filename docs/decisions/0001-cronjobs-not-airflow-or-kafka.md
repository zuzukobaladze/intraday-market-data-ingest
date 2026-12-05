# 1. CronJobs, not Airflow or Kafka

## Context

Every dataset is polled: a run fetches a window, stores the raw responses, parses,
validates and loads. The fastest source (ČEPS) publishes a new value each minute and is
polled every 15 minutes; the others publish less often, several of them once a day. The system
must survive the loss of a node and a failed or missed run without manual repair. The
assignment grades the harness for adding sources first, so time spent on scheduling
infrastructure is time not spent there.

Three approaches were compared in the design (section 5):

- **Airflow on Kubernetes**, with DAGs generated from the manifests. It gives a run
  history and a backfill UI, and the design assumed that it matches ČEZ's stack. It lost
  because running Airflow highly available is a project of its own, and it adds a
  second layer a junior has to learn.
- **Kafka between fetch and load.** It gives replay and decoupling. It lost because
  nothing here is a stream (every source is polled at one minute or slower), and it adds
  a broker to operate.
- **Kubernetes CronJobs rendered from the manifests.** Chosen.

## Decision

One CronJob per enabled dataset, rendered from the manifests
([`src/ingest/devtools/jobs.py`](../../src/ingest/devtools/jobs.py),
[`deploy/chart/ingest/templates/cronjobs.yaml`](../../deploy/chart/ingest/templates/cronjobs.yaml)).
Each run is a short Job running `ingest run <source> <dataset>`. The CronJob carries the
manifest's schedule and time zone, `concurrencyPolicy: Forbid` (a run still going when
the next is due skips the next), `startingDeadlineSeconds: 300`, `backoffLimit: 2` and
`activeDeadlineSeconds: 600`. A transaction-scoped advisory lock per dataset
(`lock_dataset` in [`src/ingest/db.py`](../../src/ingest/db.py)) keeps one writer per
dataset in the load step, also when a backfill or a reparse runs beside the schedule.

What the other two would have given is covered this way:

- **Replay:** raw payloads in object storage are the replay log (`ingest reparse`,
  [record 3](0003-insert-if-changed-and-reparse.md)).
- **Missed runs:** every run fetches its whole lookback again, so the next run fills
  what a failed or skipped one missed.
- **Backfill:** the same code with a date range, launched as a one-off Job
  (`make backfill`).
- **Run history:** the `ingest_run` table, a Grafana board and two alerts
  ([record 10](0010-staleness-alerts-and-freshness.md)).

The source contract knows nothing about the scheduler. Rendering Airflow DAGs or
publishing to Kafka later would change the renderer, not any scraper.

## What it costs

- No run UI. A failed run is found through an alert, the board, or a query on
  `ingest_run`.
- Self-healing reaches only as far back as the lookback. An outage longer than a
  dataset's lookback (two hours for two ČEPS datasets,
  [`sources/ceps/source.yaml`](../../sources/ceps/source.yaml)) leaves a gap until
  someone runs a backfill by hand.
- Both were seen once, after the laptop slept for 15.5 hours. The first run after the
  wake loaded every missed period of `ote/intraday_continuous` and
  `ceps/imbalance_price_estimate` (lookback one day). The two ČEPS datasets with a
  two-hour lookback kept a 13.5-hour gap
  ([soak record](../evidence/alerts-soak-2026-12-05.txt), section 4). A manual
  `make backfill` filled it ([backfill record](../evidence/backfill-2026-12-05.txt)).
- One minute is the CronJob floor. A source that needs faster polling needs a
  long-running worker.
- No dependencies between jobs. Each dataset runs alone.
- A Job's two retries run out before a database failover finishes (failover took 51 to
  61 s in the [chaos record](../evidence/chaos-2026-12-03.txt)). A scheduled run heals
  at its next schedule; an interrupted backfill is run again by hand.
- The rate limit is per pod, so datasets of one source that start in the same minute
  can together exceed the declared rate.

These and related limits are in [known limits](../known-limits.md) (Platform).

## When to revisit

- A source needs polling faster than one minute, or pushes data. That is where a log
  like Kafka starts to pay for itself.
- Datasets start to depend on each other, or operators need a run history and backfill
  in a UI rather than SQL and `make`.
- Several datasets of one provider must share one rate limit.
