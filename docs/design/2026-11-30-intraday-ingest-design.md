# Intraday ingest platform: design

> **Notice, added 2026-12-04.** This is the design as approved on 2026-11-30, before
> anything was built. Notes that start with **Built differently (part N)** record where
> the build differs and why; they were added on 2026-12-04. Text struck through
> (~~like this~~) was wrong about the build. Part 1 built the core and the harness, part
> 2 the cluster and the deployment, part 3 the other sources, the proof runs and the
> documents ([plans](../plans/)). The [README](../../README.md) describes the system as
> built. [Changes after approval](#changes-after-approval) lists every note. The status
> line below is the original.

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
   > **Built differently (part 2):** A node loss during a load and the failover that
   > followed lost and duplicated nothing ([chaos record](../evidence/chaos-2026-12-03.txt)).
   > After the laptop slept for 15.5 hours, the lookback filled the missed schedules as
   > far back as it reaches ([soak record](../evidence/alerts-soak-2026-12-05.txt)). The
   > older part of the gap needed a manual `make backfill`
   > ([backfill record](../evidence/backfill-2026-12-05.txt)). A manual backfill that a
   > failover interrupts is run again by hand ([known limits](../known-limits.md#platform)).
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
- A cloud deployment. ~~The OpenShift path is documented, not tested.~~
  > **Built differently (part 2):** The OpenShift path is neither built nor documented,
  > beyond one line under the README's [production gap](../../README.md#production-gap).
  > Everything ran on `kind` only.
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
| 2 | **ČEPS** public SOAP service | SOAP/XML, no auth. Values in attributes, local ISO time with offset. | 1-minute: system imbalance, activated balancing reserves, ~~balancing energy price~~. 15-minute: estimated imbalance price, ~~load, generation, cross-border flows~~. | Near-real-time system state, the main intraday price driver. Fast cadence. |
| 3 | **ENTSO-E Transparency** REST API | Free token, XML documents, UTC. Not verified (no token yet). | For CZ, DE-LU, AT, SK, PL: load and load forecast, wind/solar forecasts, physical flows. | Neighbouring fundamentals. Exercises secrets, rate limits, duplicate publications. |
| 4 | **Energy-Charts** API | JSON, no auth, CC BY 4.0 | Neighbour prices, ~~German wind/solar intraday forecast~~ | **Not built by us.** Added by a fresh agent as the proof run. |

> **Built differently (part 1):** OTE's `imbalance_settlement` always asks for version 0.
> What version 0 is, and whether later versions change the values, is not established
> ([`scraper.py`](../../sources/ote/scraper.py), [known limits](../known-limits.md#data)).

> **Built differently (part 3):** ČEPS has three datasets: `system_imbalance` and
> `activated_balancing_power` (1 minute) and `imbalance_price_estimate` (15 minutes),
> built by an agent on the paved road with the edit hook active
> ([`source.yaml`](../../sources/ceps/source.yaml)). No file in the repository records
> why the other ČEPS datasets were left out.

> **Built differently (part 3):** ENTSO-E was not built. It would be the first source
> that needs a key; the key path is covered by tests only
> ([README](../../README.md#sources-we-did-not-build)).

> **Built differently (part 3):** Energy-Charts was built by a new agent session from a
> one-line prompt, in the second round of proof runs; in the first round the session
> stopped at a platform gap ([round 1](../evidence/proof-runs/round-1.md),
> [round 2](../evidence/proof-runs/round-2.md)). It carries day-ahead prices for DE-LU,
> AT and PL only; German wind and solar forecasts (day-ahead, not intraday) came from a
> fifth source, SMARD, built the same way. OKTE stopped at its terms in round 1, and the
> owner's decision is open ([README](../../README.md#open-decisions)).

- **[call]** ENTSO-E is disabled unless its token secret exists, so the system runs
  without it. If the token has not arrived by the time source 3 is due, JAO Core
  intraday capacities (JSON, no auth, UTC, verified) takes its place.
  > **Built differently (part 3):** JAO was not built either. The agent stopped at the
  > terms, which prohibit scraping and bots on all JAO's systems although an open API
  > answers without a key, and the owner dropped the source
  > ([JAO record](../evidence/jao-stopped-at-terms-2026-12-03.md)). A source whose key
  > is not set is not disabled: its CronJob runs and each run fails with exit code 3
  > ([`_helpers.tpl`](../../deploy/chart/ingest/templates/_helpers.tpl),
  > [`runner.py`](../../src/ingest/runner.py)); `enabled: false` in the manifest turns a
  > source off ([`jobs.py`](../../src/ingest/devtools/jobs.py)).
- **[call]** Terms: OTE forbids reproducing site content without consent, and ČEPS
  publishes no licence. The repository stays private, and committed fixtures are
  ~~trimmed to the minimum that exercises the parser~~. Every manifest must state the
  terms URL, licence and whether redistribution is allowed.
  > **Built differently (part 1):** Fixtures are not trimmed. Each is the whole recorded
  > response for one local day, or one slice of a day, at most 64 KB
  > ([`fixtures.py`](../../src/ingest/devtools/fixtures.py)).

## 7. Design

### 7.1 A source is a folder

```
sources/<source_id>/
  source.yaml     manifest
  scraper.py      fetch + parse for each dataset
  fixtures/       recorded responses (secrets redacted by the recorder)
  expected/       golden parsed output
```

> **Built differently (parts 1 and 3):** Each fixture has a `.meta.json` that names the
> local day it was recorded for, and the contract checks that every parsed value lies on
> that day. Since part 3 every dataset also needs a `not-published` fixture for which
> `parse` returns nothing ([`checks.py`](../../tests/contract/checks.py)). The shared
> client redacts the source's key in stored URLs; a key in a path or a request body
> would not be redacted ([known limits](../known-limits.md#platform)).

**Manifest** declares: id, owner, terms, HTTP settings (base URL, rate limit, name of
the secret if any), and per dataset: schedule and time zone, lookback window, series
definitions (area, variable, unit, resolution), value bounds, and a freshness target.

> **Built differently (parts 1 and 3):** A dataset also has `lookahead` (how far ahead
> the scheduled window reaches; zero by default) and a required `period_indexed` (true
> when periods are numbered within a local day; it turns on the clock-change fixture
> check). Part 3 added `http.not_published_status`: a 4xx status with a fixed body that
> means "nothing yet" ([`manifest.py`](../../src/ingest/manifest.py),
> [`http.py`](../../src/ingest/sdk/http.py)).

**Code contract**, per dataset:

- `fetch(window, client) -> raw payloads`. The only place network access happens, and
  only through the client the platform passes in (rate limiting, retries with backoff,
  identifying User-Agent, timeouts).
- `parse(raw bytes) -> observations`. Pure: no network, no clock, no files.
  > **Built differently (part 1):** `parse` takes the stored payload: the bytes, the
  > status, and the `meta` that `fetch` wrote, all kept beside the raw payload, so a
  > reparse still works. The SDK also has `ParseError`: `parse` raises it for an error
  > document, an empty body or an HTML error page, and the run fails. For a
  > "not published yet" answer `parse` returns nothing, and the run is recorded as
  > `empty` ([`source.py`](../../src/ingest/sdk/source.py),
  > [record 4](../decisions/0004-fetch-parse-split-and-sdk-only-imports.md)).

The split is the main guardrail. A pure parser can be tested from fixtures with the
network blocked, and any stored raw payload can be re-parsed after a bug fix.

An **observation** is: series key, delivery start in UTC, value, and optionally the
source's own publication time. Naive datetimes are rejected. A shared helper converts
"local date + period index" to UTC and owns the 92/96/100-period logic.

### 7.2 What one run does

1. Compute the window: ~~the scheduled period plus the manifest's lookback~~.
2. Fetch, and write each raw payload to object storage with its request, status, time
   and hash. Raw is never modified.
3. Parse, then validate: model checks, bounds, no duplicate keys, ~~expected count~~.
4. Load: insert a row only if the value differs from the latest known value for that
   series and delivery time.
5. Record the run (window, counts, outcome).

> **Built differently (part 1), steps 1 and 2:** The window runs from now minus
> `lookback` to now plus `lookahead` (`scheduled_window` in
> [`runner.py`](../../src/ingest/runner.py)). Beside each payload a `.meta.json` holds
> the URL, status, media type, fetch time, run kind, the source's own `meta` fields and
> the SHA-256 of the content; a request body is not stored
> ([`rawstore.py`](../../src/ingest/rawstore.py)).

> **Built differently (part 1), step 3:** No expected count is checked at run time.
> Validation checks declared series only, bounds, alignment to the resolution,
> duplicates, and that a publication time is not after the fetch; the runner also
> rejects a payload whose fetch time is outside the run
> ([`validate.py`](../../src/ingest/validate.py),
> [`runner.py`](../../src/ingest/runner.py)). A day's full count is checked by the
> contract on clock-change fixtures only, and only for datasets that are
> `period_indexed` or split a day over several requests
> ([`checks.py`](../../tests/contract/checks.py)).

> **Built differently (part 1), step 4:** Only the value is compared, with the latest
> stored row, and a row whose `known_at` is at or before that row's is dropped. Every
> run kind takes a lock per dataset at the start of its load transaction
> ([`db.py`](../../src/ingest/db.py),
> [record 3](../decisions/0003-insert-if-changed-and-reparse.md)).

Outcomes are `ok`, `empty` (source has not published yet; normal until the freshness
target is missed) and `failed` (raw kept, nothing loaded, alert).

> **Built differently (part 2):** A failed run does not alert by itself; the CronJob
> alert fires after three intervals without success. Exit codes tell the CronJob what to
> do: 0 for `ok` or `empty`, 1 and 2 are retried, 3 (validation, `ParseError`) fails the
> Job at once. A run that died without an outcome is closed as failed by the next run of
> its dataset after 15 minutes
> ([record 9](../decisions/0009-failure-classes-exit-codes-dead-runs.md)).

Because every run re-fetches its lookback window and loading is insert-if-changed,
runs are idempotent and each one repairs the gaps left by earlier failures. Backfill
is the same code with an explicit date range, launched as a one-off Job.

### 7.3 Data model

- `series`: registry of source, dataset, area, variable, unit, resolution.
  > **Built differently (part 2):** `series` also holds the dataset's freshness target,
  > kept current from the manifest; a series' unit and resolution cannot change once
  > loaded ([`0004_series_freshness.sql`](../../db/migrations/0004_series_freshness.sql),
  > [`db.py`](../../src/ingest/db.py)).
- `observation` (time-partitioned): series, `delivery_start`, `known_at`, `value`
  (nullable), `source_published_at` (nullable), `backfilled` flag, raw object
  reference, run id. Key: series + `delivery_start` + `known_at`. Append-only in
  normal running.
- `ingest_run`: one row per run, with kind `scheduled`, `backfill` or `reparse`.
- Views: latest value per delivery time, and value **as of** a given moment.
  > **Built differently (part 1):** `observation_latest` is a view; as-of is a function,
  > `observation_as_of(ts, include_backfilled)`. Of the visible rows of one period, the
  > one with the greatest `known_at` wins, also against a later publication time. This
  > tie rule is an open question; the recommendation is to keep it until a source
  > states publication times
  > ([`0003_as_of_earliest_gap_fill.sql`](../../db/migrations/0003_as_of_earliest_gap_fill.sql),
  > [record 2](../decisions/0002-bitemporal-observation-table.md),
  > [README](../../README.md#open-decisions)).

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
  > **Built differently (part 1):** The opt-in (`include_backfilled = true`) fills only
  > periods with no visible row, with the earliest-known row that has no publication
  > time, flagged `backfilled` or not. It never overrides a row known at `ts`, and it is
  > not point-in-time safe. This gap-fill rule is an open question; the recommendation
  > is to keep it until a source states publication times
  > ([record 2](../decisions/0002-bitemporal-observation-table.md),
  > [README](../../README.md#open-decisions)).
- A re-parse after a parser fix overwrites the rows from that payload (same key) and is
  recorded as a `reparse` run. This is the one case where history is rewritten.
  > **Built differently (part 1):** A reparse deletes the rows loaded from the payloads
  > it parses, then writes every parsed row again with its original `known_at` (an
  > upsert, not insert-if-changed). It skips a payload whose parse raises `ParseError`
  > and fails if all do ([`runner.py`](../../src/ingest/runner.py),
  > [record 3](../decisions/0003-insert-if-changed-and-reparse.md)).
- A null value means the source explicitly reported no value. Null counts as a value
  for insert-if-changed. A key that silently disappears from a later response is not
  inferred as withdrawn; that is a known limit.
  > **Built differently (part 3):** Null is also stored for a value that cannot be a
  > real reading (outside the market or physical limits, such as -999) and that the
  > provider does not define. A value that could be real is stored as reported: ČEPS's
  > estimated price of 0 was stored as null at first and is stored as 0 since
  > 2026-12-04 ([`AGENTS.md`](../../AGENTS.md), [README](../../README.md#the-data)).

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
| Scheduling | One CronJob ~~per source and schedule~~, rendered from manifests; `concurrencyPolicy: Forbid`, a starting deadline, bounded retries | **[decided]** |
| Monitoring | Trimmed kube-prometheus-stack. Alerts: CronJob has not succeeded recently; a series is staler than its target. Freshness is read from the database by an off-the-shelf SQL exporter. | **[call]** |
| Secrets | Kubernetes Secrets created from untracked variables | Production path (external secret store) documented only |
| CI | GitHub Actions calling `make` targets, so any CI can run the same checks | **[call]** |

> **Built differently (part 2), infrastructure as code:** Stage 2 creates three
> namespaces, because they are the charts' defaults: `cnpg-system` for the database
> operator, `ingest`, and `monitoring`
> ([part 2 plan](../plans/2026-12-02-part2-cluster-and-deploy.md), deviations;
> [record 8](../decisions/0008-terraform-two-stages-and-rendered-jobs.md)).
> Terraform's Helm provider installs the releases; CI checks the chart with the Helm 4 CLI, pinned to
> 4.3.2 ([`deploy.yml`](../../.github/workflows/deploy.yml)).

> **Built differently (parts 1 and 2), scheduling:** One CronJob per dataset of every
> enabled source, from a job list that `ingest render-jobs` writes at deploy
> ([`jobs.py`](../../src/ingest/devtools/jobs.py),
> [`cronjobs.yaml`](../../deploy/chart/ingest/templates/cronjobs.yaml)). Exit code 3
> fails the Job at once (`podFailurePolicy`). An advisory lock per dataset keeps one
> writer in the load step, also when a backfill or a reparse runs beside the schedule
> ([record 1](../decisions/0001-cronjobs-not-airflow-or-kafka.md)).

> **Built differently (part 2), monitoring:** The two alerts are rendered per job from
> the same list: one `IngestCronJobNotSucceeding` and one `IngestSeriesStale` rule per
> job, plus one `IngestSeriesStale` rule that fires when there are no freshness metrics
> at all. Alertmanager has no receiver
> ([`alerts.yaml`](../../deploy/chart/ingest/templates/alerts.yaml),
> [record 10](../decisions/0010-staleness-alerts-and-freshness.md)).

> **Built differently (part 2), secrets:** Only source keys come from an untracked
> variable (`source_secrets`, [`ingest.tf`](../../deploy/terraform/platform/ingest.tf)).
> Terraform generates the object-store, exporter and Grafana passwords
> (`random_password`), and the database operator generates the application's database
> secret ([`objectstore.tf`](../../deploy/terraform/platform/objectstore.tf),
> [`database.tf`](../../deploy/terraform/platform/database.tf)).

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
| Editing shared code or tests to get green | Path-scope check, ~~run as an ordinary CI job so it does not depend on the hosting plan~~: a source change may touch only `sources/<id>/`. A change outside that must be declared as a shared-code change, which also triggers the end-to-end test. |
| Missing owner, terms, schedule or freshness target | Manifest schema validation |
| Secrets in code or fixtures | Secret scan |
| Broken deployment | Chart render and schema validation, Terraform validate, end-to-end smoke test on `kind` |

> **Built differently (parts 1 and 2), the gate:** Not every row is in `make check`. The
> secret scan is the CI job `secrets` (gitleaks), the deployment checks are
> `make check-deploy` and `e2e`, and the path-scope check is the CI job `scope`. `e2e`
> runs on pushes to `main`, by hand, and on pull requests with the `shared-change` label
> ([`ci.yml`](../../.github/workflows/ci.yml),
> [`deploy.yml`](../../.github/workflows/deploy.yml)).

> **Built differently (part 1), import rules:** Three checks: a static lint that allows
> only `ingest.sdk`, `defusedxml` and a short standard-library list, and rejects `eval`,
> `open`, suppression comments and stray files; import-linter; and ruff's banned-API
> rule for network and clock calls
> ([`source_lint.py`](../../src/ingest/devtools/source_lint.py),
> [record 4](../decisions/0004-fetch-parse-split-and-sdk-only-imports.md)). The lint is
> static and can be evaded with deliberate effort
> ([known limits](../known-limits.md#harness)).

> **Built differently (part 3), determinism:** The golden comparison sorts rows, so it
> did not catch a `parse` that iterates a set
> ([rejected row 5](../evidence/rejected/05-set-order.txt)). The contract now also
> parses every fixture in child processes under three hash seeds and compares the
> rows unsorted ([`checks.py`](../../tests/contract/checks.py)).

> **Built differently (part 1), path scope:** `scope` is its own workflow on
> `pull_request_target`, so the checker and the workflow come from the base branch and
> a pull request cannot edit its own judge. It always reports, but it blocks a merge
> only if the repository makes it a required status check, which depends on the hosting
> plan, or a reviewer looks at it. The `shared-change` label alone turns it green
> ([`scope.yml`](../../.github/workflows/scope.yml),
> [record 5](../decisions/0005-scope-check-and-edit-hook.md)).

**Agent constraints**: ~~permission rules that deny edits outside the allowed paths
during a source change, and a hook that will not let the agent finish with failing
checks.~~

> **Built differently (parts 1 and 3):** A PreToolUse hook
> ([`guard_paths.py`](../../.claude/hooks/guard_paths.py)) blocks the edit tools outside
> `sources/<id>/`. It guides and is not a gate: a shell command can write any file, and
> with the maintainer override on it allows every path except `.claude/`, which only a
> human edits, with or without the override. A Stop hook
> ([`check_before_stop.py`](../../.claude/hooks/check_before_stop.py)) runs `make check`
> when a session with uncommitted work tries to finish, and blocks once per turn, so a
> session can still end with failing checks
> ([rejected row 12](../evidence/rejected/12-stop-hook.txt)).

**Review**: pull request template, ~~code owners~~, and **[call]** an advisory AI review
against a rubric kept in the repository. Mechanical checks gate; the AI review advises.

> **Built differently (part 1):** No code owners file was added, and no file in the
> repository records why ([record 5](../decisions/0005-scope-check-and-edit-hook.md)).
> The advisory review runs locally (`make ai-review`), not in CI.

**Evidence**, kept in the repository:

- The proof run: a fresh agent, one-line prompt, Energy-Charts added, checks green.
  > **Built differently (part 3):** It took two rounds. In round 1 three sessions stopped
  > and asked, and built nothing. After two fixes to the paved road, round 2 built
  > Energy-Charts and SMARD, both green without help, and both were merged
  > ([round 1](../evidence/proof-runs/round-1.md),
  > [round 2](../evidence/proof-runs/round-2.md)).
- **[call]** The same prompt run three times on different sources, reporting how many
  went green without help. The harness is measured, not asserted.
  > **Built differently (part 3):** Three prompts for three providers in round 1, none
  > green; two of them again in round 2, both green. The OKTE prompt was not run again.
  > Round 3 ran one held-out prompt (PSE); it stopped correctly at the terms rule
  > ([README](../../README.md#proof-runs)).
- One rejected pull request per row of the table above.
  > **Built differently (part 3):** Thirteen rejected changes, one per guardrail. Rows 1
  > to 10 are pull requests closed unmerged; rows 11 to 13 act inside an agent session or
  > at run time, so their evidence is a saved transcript or log. Row 5 was not caught at
  > first, and the check was fixed ([rejected changes](../evidence/rejected/README.md)).
- Short decision records for the choices in sections 5 to 7.

## 8. Who builds what

- ~~The candidate writes the SDK contract (observation model, source protocol, time
  helper) by hand, with review.~~ It is small and it is the code most likely to be
  walked through in the interview. **[decided]**
  > **Built differently (parts 1 to 3):** All code, the SDK contract included, was
  > written by AI agents. A controller session gave each task to an implementer agent,
  > and a separate reviewer agent read every task's change. The human owner made the
  > decisions ([README](../../README.md#how-this-was-built)).
- Agents build the rest under the candidate's direction, following the order below.

## 9. Order of work

1. Skeleton, SDK contract, checks and CI, with a fake source.
2. OTE end to end, run locally.
3. Infrastructure as code, deployment, monitoring, chaos test.
4. ČEPS, then ENTSO-E (or JAO), using only the paved road; fix every friction point.
5. Proof runs and rejected pull requests.
6. README, decision records, submission.

> **Built differently (part 3):** Step 4 built ČEPS only: JAO stopped at its terms and
> ENTSO-E was not built (section 6). Step 5 took two rounds of proof runs (section 7.5).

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
  > **Built differently (parts 1 and 2):** Retired. TimescaleDB's open-source edition
  > runs on the arm64 build laptop, in the development container and in the cluster,
  > where the operator mounts the stock `timescaledb-oss` extension image
  > ([`variables.tf`](../../deploy/terraform/platform/variables.tf),
  > [chaos record](../evidence/chaos-2026-12-03.txt)). The fallback was not needed. No
  > evidence file records the machine's architecture.
- ENTSO-E token issuing takes up to three working days and has an open defect.
  > **Built differently (part 3):** Not retired, and no longer in the way: ENTSO-E was
  > not built ([known limits](../known-limits.md#data), "Not built"). The key path is
  > covered by tests only.
- Memory footprint of the full stack on a laptop.
  > **Built differently (part 3):** Retired. With all nine datasets scheduled, the four
  > node containers used 4.37 GiB together, with 7.748 GiB given to Docker
  > ([footprint record](../evidence/footprint-2026-12-05.txt)). With the OTE datasets
  > only, they used 4.17 GiB ([earlier record](../evidence/footprint-2026-12-02.txt)).
- OTE spring clock-change day (92 periods) was not observed live.
  > **Built differently (part 1):** Still open. OTE's clock-change fixtures are of the
  > autumn day (2026-10-25, 100 periods); the 92-period day rests on the time helper's
  > tests ([`test_timeutil.py`](../../tests/sdk/test_timeutil.py)). The contract needs
  > one clock-change day, not both ([known limits](../known-limits.md#harness)).

## Changes after approval

Every note marked **Built differently**, by section:

- 2, goal 4: a node loss and failover lost nothing; missed schedules were filled as far
  back as the lookback reaches, the rest by a manual backfill; an interrupted manual
  backfill is run again by hand.
- 3: the OpenShift path is neither built nor documented.
- 6: OTE's imbalance settlement reads version 0 only.
- 6: ČEPS has three datasets, not seven.
- 6: ENTSO-E was not built.
- 6: Energy-Charts was built in proof-run round 2, with prices only; SMARD added the
  German forecasts; OKTE is open.
- 6: JAO was not built (its terms prohibit bots); a source without its key fails its
  runs instead of being disabled.
- 6: fixtures are whole recorded responses of at most 64 KB, not trimmed.
- 7.1: fixtures name their recorded day, a `not-published` fixture is required, and
  redaction is by the client.
- 7.1: the manifest also has `lookahead`, `period_indexed` and
  `http.not_published_status`.
- 7.1: `parse` takes the stored payload (bytes, status, `meta`); the SDK has
  `ParseError`; "not published yet" makes `parse` return nothing.
- 7.2, steps 1 and 2: the window is now minus lookback to now plus lookahead; the
  payload metadata holds no request body.
- 7.2, step 3: no expected count at run time; other checks added.
- 7.2, step 4: insert-if-changed compares the value only, drops older rows, and runs
  under a dataset lock.
- 7.2: outcomes map to exit codes; a failed run alerts only through the CronJob alert;
  dead runs are closed after 15 minutes.
- 7.3: `series` also holds the freshness target.
- 7.3: as-of is a function; its tie rule is an open question with a recommendation.
- 7.3: the backfill opt-in fills only gaps, with the earliest-known row; an open
  question with a recommendation.
- 7.3: reparse deletes, then upserts, and skips `ParseError` payloads.
- 7.3: null also stands for an undefined value that cannot be a real reading; ČEPS's 0
  is stored as 0.
- 7.4: three namespaces, the charts' defaults; releases by Terraform's Helm provider;
  chart checked with Helm 4.
- 7.4: one CronJob per dataset, `podFailurePolicy` on exit code 3, a lock per dataset.
- 7.4: alert rules are rendered per job, plus one for missing metrics; no alert
  receiver.
- 7.4: only source keys come from an untracked variable; Terraform and the operator
  generate the other secrets.
- 7.5: secret scan, deployment checks and scope are CI jobs outside `make check`.
- 7.5: import rules are a static allowlist lint, import-linter and banned-API.
- 7.5: the determinism check also parses in child processes under other hash seeds.
- 7.5: scope runs on `pull_request_target` and blocks a merge only as a required check
  or when a reviewer looks at it.
- 7.5: agent constraints are a PreToolUse hook, which blocks `.claude/` also under the
  override, and a Stop hook that blocks once.
- 7.5: no code owners; the advisory review runs locally.
- 7.5: the proof run took two rounds.
- 7.5: three prompts in round 1, two in round 2.
- 7.5: thirteen rejected changes, ten as pull requests.
- 8: all code was written by AI agents under review; the owner made the decisions.
- 9: step 4 built ČEPS only; step 5 took two rounds.
- 11: TimescaleDB on arm64 retired.
- 11: ENTSO-E token not retired; ENTSO-E not built.
- 11: footprint retired, with all nine datasets scheduled.
- 11: OTE spring clock change still open.
