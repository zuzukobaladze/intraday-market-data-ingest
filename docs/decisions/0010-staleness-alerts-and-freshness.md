# 10. Staleness alerts per job, and what freshness means

## Context

Without a workflow engine, the alerts are the run history an operator sees
([record 1](0001-cronjobs-not-airflow-or-kafka.md)). Two different things can go wrong.
Runs can fail. Or runs can succeed while nothing new arrives: the provider stopped
publishing, or `empty` goes on for longer than it should. The design treats `empty` as
normal "until the freshness target is missed" (7.2), so the second case needs its own
measure.

Alternatives:

- **Only a "job failing" alert.** Rejected: a dataset whose runs are all `empty` or `ok`
  with nothing new would never alert.
- **One staleness rule for all series**, as the part 2 plan said. Rejected: the probe's
  example series, run only by hand, would alert about three hours after any `make up`
  (its `freshness: PT3H`, [`sources/example/source.yaml`](../../sources/example/source.yaml)),
  and a dataset removed from the manifests would alert forever, because its series keep
  their target (comment in `alerts.yaml`).

## Decision

**Age** (`age_seconds`) is the time since the system last stored a row for a series: a
new delivery period or a changed value. It is `now()` minus the newest `known_at` of the
series, in the view `series_staleness`
([`db/migrations/0004_series_freshness.sql`](../../db/migrations/0004_series_freshness.sql)).
**Freshness** is the target: the dataset's `freshness` in its manifest, applied to every
series of the dataset and kept current by `sync_series`
([`src/ingest/db.py`](../../src/ingest/db.py)).
The manifest rule (AGENTS.md, step 3): the longest normal gap between new values of any
one series of the dataset, plus a margin; a once-a-day auction needs more than a day.

An off-the-shelf SQL exporter reads the view through the replicas-only service as a
read-only role and exports `ingest_series_age_seconds` and
`ingest_series_freshness_target_seconds`
([`deploy/terraform/platform/monitoring.tf`](../../deploy/terraform/platform/monitoring.tf)).

**Two alerts**, rendered per job from the same list as the CronJobs
([`deploy/chart/ingest/templates/alerts.yaml`](../../deploy/chart/ingest/templates/alerts.yaml)):

- `IngestCronJobNotSucceeding`: no success for three intervals of the schedule, at least
  15 minutes; 26 hours when the schedule has no fixed interval. A CronJob that never
  succeeded counts from its creation.
- `IngestSeriesStale`: a series' age is above its target for 10 minutes. One rule per
  job, selecting its source and dataset, so the probe and removed datasets have no rule.
  One more rule fires when there are no freshness-target metrics at all, so it does not
  go silent when the exporter or its database target is down.

Evidence: both alerts fired and resolved in the cluster; the first 926 s after the last
success, the second after its 10-minute wait, with one series' target set to 1 second by
hand ([alert record](../evidence/alerts-2026-12-02.txt)).

## What it costs

- One target per dataset: a series that updates more often than the slowest in its
  dataset is checked against the slow one's target.
- The age is overstated when the newest thing learned was a revision of a delivery more
  than 31 days old: a false alert, never a missed one.
- The 26-hour threshold is flat. A weekday-only schedule would alert at weekends.
- A series with no rows has no age and cannot fire; the CronJob alert covers it.
- The "no metrics" rule also fires when the exporter is up but every query fails.
- Alertmanager has no receiver: alerts fire in Prometheus and go nowhere.
- 28 of the 34 targets of the scheduled series have been exercised by one untouched
  three-hour window only, with no alert; the ida and SMARD targets were not tested.
  `ote/intraday_continuous` used at most 33% of its target. `ote/imbalance_settlement`
  used 48% over a gap that began at the first load after deployment, 23 h earlier (a
  full day: about 50%). One window is not a long idle run
  ([soak record](../evidence/soak-2026-12-05.txt), [known limits](../known-limits.md#data)).

## When to revisit

- Before production: an alert receiver, and a Watchdog alert so that a silent
  Prometheus is noticed.
- A dataset mixes fast and slow series: freshness per series in the manifest.
- Many sources or long history: a per-series last-known column instead of the view's
  scan (a `shortcut:` comment in the migration).
