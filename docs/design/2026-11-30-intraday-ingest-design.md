# Intraday ingest platform: design

Status: draft for approval · 2026-11-30

Legend: **[decided]** = agreed with the candidate in conversation. **[call]** = the
author's choice, open to correction.

## 1. Intent

A take-home case study for ČEZ (Senior Data Engineer, Intraday Trading). The brief:
a highly available scraping and processing system for public intraday energy data,
with deployment and infrastructure as code, where someone else, including a junior
working with an LLM agent, can add a new scraping target without bad engineering
practice creeping in. It is judged on agentic engineering, data engineering, devops
and energy domain, in that order.

So the product is the **repository as a harness**. The scrapers are examples that
prove the harness works. The likely reader runs intraday algorithmic trading, so the
data must be safe for backtesting: a query must be able to see only what was known at
a given moment.

## 2. Goals

1. Adding a source means adding one folder. No change to shared code, database schema,
   deployment templates or CI.
2. Bad practice fails a check, mechanically. Prose rules are a second line only.
3. Proof that 1 and 2 hold: recorded runs of a fresh agent adding a source from a
   one-line prompt, and of deliberately bad changes being rejected.
4. Ingestion survives the loss of one worker node, a failed run, a missed schedule and
   a database failover, without manual repair and without duplicate or lost data.
5. One command brings the whole system up on a laptop from infrastructure as code.
6. Every stored value carries delivery time and the time we first knew it.
7. The candidate can explain every component from experience.

## 3. Non-goals

- Kafka, Airflow, or any streaming layer (see section 5).
- Order-book or tick data, paid or private feeds, headless-browser scraping.
- Event-shaped data such as outages (a unit, a start, an end, revisions). It does not
  fit the one-value-per-period model. Adding a second, event contract is the documented
  extension path and is shared-code work, not a source change. **[call]**
- A serving API, trader dashboards, forecasting, currency conversion.
- A cloud deployment. The OpenShift path is documented, not tested.
- Multi-cluster or multi-region availability.

## 4. Anti-goals

- A junior path that requires touching shared code.
- Guardrails that exist only as written instructions.
- A demo that needs a secret or a paid account to produce data.
- Breaching a source's terms of use or rate limits.
- Technology the candidate cannot defend live.

## 5. Approaches considered

| | How it runs | Why not / why |
|---|---|---|
| **A. Kubernetes CronJobs rendered from source manifests** **[decided]** | Each manifest becomes CronJobs. One run fetches, stores raw, validates, loads. | Smallest thing that meets the availability goal. Everything in it is in the candidate's production experience. Leaves time for the harness, which is graded first. |
| B. Airflow on Kubernetes | DAGs generated from manifests | Gives a run-history and backfill UI, and matches ČEZ's stack. Running it highly available is a project in itself, and it adds a second layer for a junior. |
| C. Kafka between fetch and load | Fetchers publish, consumers load | Gives replay and decoupling. Every source here is polled at one minute or slower, so nothing is a stream, and it adds a broker to operate. |

What A gives up, and how it is covered: raw payloads in object storage are the replay
log; a Grafana board and staleness alerts stand in for a run UI; the source contract
knows nothing about the scheduler, so rendering Airflow DAGs or publishing to Kafka
later changes the renderer and no scraper. One minute is the CronJob floor. A source
needing faster polling would need a long-running worker, and that is the point where a
log like Kafka starts to pay for itself.

## 6. Sources

Verified by live requests on 2026-11-30 unless marked.

| # | Source | Shape | Datasets | Why it is here |
|---|---|---|---|---|
| 1 | **OTE-CR** public SOAP service | SOAP/XML, no auth. Local delivery date plus period index 1..96 (100 or 92 on clock-change days). | Intraday auctions IDA1/2/3, continuous intraday, day-ahead (15 min), imbalance settlement (versioned). Only the `...PeriodE` operations; the hourly ones stopped in 2024/2025. | The Czech market results. Hard time handling, revisions, mixed CZK/EUR, and "not yet published" returned as an empty success. |
| 2 | **ČEPS** public SOAP service | SOAP/XML, no auth. Values in attributes, local ISO time with offset. | 1-minute: system imbalance, activated balancing reserves, balancing energy price. 15-minute: estimated imbalance price, load, generation, cross-border flows. | Near-real-time system state, the main intraday price driver. Fast cadence. |
| 3 | **ENTSO-E Transparency** REST API | Free token, XML documents, UTC. Not verified (no token yet). | For CZ, DE-LU, AT, SK, PL: load and load forecast, wind/solar forecasts, physical flows. | Neighbouring fundamentals. Exercises secrets, rate limits, duplicate publications. |
| 4 | **Energy-Charts** API | JSON, no auth, CC BY 4.0 | Neighbour prices, German wind/solar intraday forecast | **Not built by us.** Added by a fresh agent as the proof run. |

- **[call]** ENTSO-E is disabled unless its token secret exists, so the system runs
  without it. If the token has not arrived by the time source 3 is due, JAO Core
  intraday capacities (JSON, no auth, UTC, verified) takes its place.
- **[call]** Terms: OTE forbids reproducing site content without consent, and ČEPS
  publishes no licence. The repository stays private, and committed fixtures are
  trimmed to the minimum that exercises the parser. Every manifest must state the
  terms URL, licence and whether redistribution is allowed.

## 7. Design

### 7.1 A source is a folder

```
sources/<source_id>/
  source.yaml     manifest
  scraper.py      fetch + parse for each dataset
  fixtures/       recorded responses (secrets redacted by the recorder)
  expected/       golden parsed output
```

**Manifest** declares: id, owner, terms, HTTP settings (base URL, rate limit, name of
the secret if any), and per dataset: schedule and time zone, lookback window, series
definitions (area, variable, unit, resolution), value bounds, and a freshness target.

**Code contract**, per dataset:

- `fetch(window, client) -> raw payloads`. The only place network access happens, and
  only through the client the platform passes in (rate limiting, retries with backoff,
  identifying User-Agent, timeouts).
- `parse(raw bytes) -> observations`. Pure: no network, no clock, no files.

The split is the main guardrail. A pure parser can be tested from fixtures with the
network blocked, and any stored raw payload can be re-parsed after a bug fix.

An **observation** is: series key, delivery start in UTC, value, and optionally the
source's own publication time. Naive datetimes are rejected. A shared helper converts
"local date + period index" to UTC and owns the 92/96/100-period logic.

### 7.2 What one run does

1. Compute the window: the scheduled period plus the manifest's lookback.
2. Fetch, and write each raw payload to object storage with its request, status, time
   and hash. Raw is never modified.
3. Parse, then validate: model checks, bounds, no duplicate keys, expected count.
4. Load: insert a row only if the value differs from the latest known value for that
   series and delivery time.
5. Record the run (window, counts, outcome).

Outcomes are `ok`, `empty` (source has not published yet; normal until the freshness
target is missed) and `failed` (raw kept, nothing loaded, alert).

Because every run re-fetches its lookback window and loading is insert-if-changed,
runs are idempotent and each one repairs the gaps left by earlier failures. Backfill
is the same code with an explicit date range, launched as a one-off Job.

### 7.3 Data model

- `series`: registry of source, dataset, area, variable, unit, resolution.
- `observation` (time-partitioned): series, `delivery_start`, `known_at`, `value`
  (nullable), `source_published_at` (nullable), `backfilled` flag, raw object
  reference, run id. Key: series + `delivery_start` + `known_at`. Append-only in
  normal running.
- `ingest_run`: one row per run, with kind `scheduled`, `backfill` or `reparse`.
- Views: latest value per delivery time, and value **as of** a given moment.

Time semantics **[call]**:

- `known_at` is the time the raw payload was **fetched**, not the time it was loaded.
  Re-parsing a stored payload therefore keeps its original `known_at`.
- `source_published_at` is filled only when the source states it (for example a
  document creation time). It is never estimated.
- The as-of view uses `source_published_at` when present, otherwise `known_at`.
- Backfilled history is fetched today, so its `known_at` is today. Such rows carry
  `backfilled = true`. Without a source publication time they are invisible to as-of
  queries before the backfill date; a backtest must opt in to them explicitly. This is
  deliberate: the system does not claim knowledge it did not have.
- A re-parse after a parser fix overwrites the rows from that payload (same key) and is
  recorded as a `reparse` run. This is the one case where history is rewritten.
- A null value means the source explicitly reported no value. Null counts as a value
  for insert-if-changed. A key that silently disappears from a later response is not
  inferred as withdrawn; that is a known limit.

One narrow table means a new source never needs a schema migration. Migrations exist
only for shared code and are versioned SQL applied by a Job at deploy. Values are
stored in the unit and currency reported.

### 7.4 Platform

| Part | Choice | Notes |
|---|---|---|
| Language and tooling | Python, one container image, one CLI | **[decided]** Python |
| Cluster | `kind`, 1 control-plane + 3 workers | **[decided]** |
| Infrastructure as code | Terraform in two stages: cluster, then everything in it; Helm for releases | **[decided]** Terraform + Helm. Two stages because providers cannot be configured from a cluster created in the same apply. |
| Database | PostgreSQL via CloudNativePG, 3 instances, with TimescaleDB open-source edition | **[call]** No custom image. Hypertables only; compression and continuous aggregates are licensed features and not needed. |
| Raw storage | SeaweedFS behind the plain S3 API, bucket versioning on | **[call]** MinIO's free edition was archived upstream in April 2026. Any S3 endpoint, including a MinIO estate, replaces it by configuration. |
| Scheduling | One CronJob per source and schedule, rendered from manifests; `concurrencyPolicy: Forbid`, a starting deadline, bounded retries | **[decided]** |
| Monitoring | Trimmed kube-prometheus-stack. Alerts: CronJob has not succeeded recently; a series is staler than its target. Freshness is read from the database by an off-the-shelf SQL exporter. | **[call]** |
| Secrets | Kubernetes Secrets created from untracked variables | Production path (external secret store) documented only |
| CI | GitHub Actions calling `make` targets, so any CI can run the same checks | **[call]** |

`make up` creates everything. `make chaos` stops a worker node and shows ingestion
continuing and the gap healing. Target footprint: 8 GB of memory.

### 7.5 The harness

**Paved road**

- `AGENTS.md` at the root (with `CLAUDE.md` pointing to it): short rules with reasons,
  a map of the repository, and the list of files a source change may touch.
- A scaffold command that creates a source folder whose tests fail until it is filled in.
- A recorder command that captures a live response into `fixtures/`, redacting secrets.
- An `add-source` skill: research the source and its terms, record, fill the manifest,
  write `parse`, run the checks, open a pull request from the template.

**Checks that gate a merge** (`make check`, same locally and in CI)

| Bad practice | What stops it |
|---|---|
| Network or storage libraries used directly in a source | Import rules: sources may import only the SDK |
| Naive or local datetimes | Lint rule plus model validation |
| No tests, or tests that hit the network | Contract tests are generated for every dataset; network is blocked; a dataset without a fixture fails |
| Parser that is not deterministic | Golden output comparison |
| Clock-change days mishandled | Property test on the shared helper; sources using period indexes must include a clock-change fixture |
| Editing shared code or tests to get green | Path-scope check, run as an ordinary CI job so it does not depend on the hosting plan: a source change may touch only `sources/<id>/`. A change outside that must be declared as a shared-code change, which also triggers the end-to-end test. |
| Missing owner, terms, schedule or freshness target | Manifest schema validation |
| Secrets in code or fixtures | Secret scan |
| Broken deployment | Chart render and schema validation, Terraform validate, end-to-end smoke test on `kind` |

**Agent constraints**: permission rules that deny edits outside the allowed paths
during a source change, and a hook that will not let the agent finish with failing
checks.

**Review**: pull request template, code owners, and **[call]** an advisory AI review
against a rubric kept in the repository. Mechanical checks gate; the AI review advises.

**Evidence**, kept in the repository:

- The proof run: a fresh agent, one-line prompt, Energy-Charts added, checks green.
- **[call]** The same prompt run three times on different sources, reporting how many
  went green without help. The harness is measured, not asserted.
- One rejected pull request per row of the table above.
- Short decision records for the choices in sections 5 to 7.

## 8. Who builds what

- The candidate writes the SDK contract (observation model, source protocol, time
  helper) by hand, with review. It is small and it is the code most likely to be
  walked through in the interview. **[decided]**
- Agents build the rest under the candidate's direction, following the order below.

## 9. Order of work

1. Skeleton, SDK contract, checks and CI, with a fake source.
2. OTE end to end, run locally.
3. Infrastructure as code, deployment, monitoring, chaos test.
4. ČEPS, then ENTSO-E (or JAO), using only the paved road; fix every friction point.
5. Proof runs and rejected pull requests.
6. README, decision records, submission.

If time runs short, cut in this order **[call]**: the three repeated proof runs (keep
one), the advisory AI review, ENTSO-E (use JAO, which needs no token), the 15-minute
ČEPS datasets. Never cut: the checks table, one proof run, the rejected pull requests,
the chaos test, one-command bring-up.

Evidence of a rejected change is the saved output of the failing check, kept in the
repository, so it does not depend on branch protection or on reviewer access to CI.

## 10. Left to the builder

- Library choices within the constraints above (HTTP, XML, validation, type checker,
  migration tool, secret scanner).
- SOAP is done with request templates and an XML parser, not a SOAP framework.
- Exact manifest schema, object key layout, chart structure, metric names.
- How the chart reads the manifests, as long as no CronJob is written by hand.

## 11. Risks to retire first

- The TimescaleDB extension image on Apple Silicon is unconfirmed. Test it before
  anything depends on it. Fallback: native PostgreSQL partitioning, same schema.
- ENTSO-E token issuing takes up to three working days and has an open defect.
- Memory footprint of the full stack on a laptop.
- OTE spring clock-change day (92 periods) was not observed live.
