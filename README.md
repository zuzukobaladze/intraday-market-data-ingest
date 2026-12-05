# Intraday market data ingest

A platform that scrapes public intraday electricity-market data into one time-series
database. It runs on Kubernetes from infrastructure as code. Each data source is one
folder, and adding a source never needs a change to shared code, the database schema,
the deployment or CI.

It was built as a take-home assignment: a highly available scraping system, with
deployment and infrastructure as code, where someone else can add a new source easily,
also a junior working with an LLM agent. The repository is private, because the data
of two providers may not be redistributed.

## What it proves, and where to look first

- **A new agent session added a source from one line of prompt, without help.** Round 1
  of the proof runs built nothing: three sessions stopped and asked. Two fixes to the
  paved road followed. In round 2 the same two prompts each built a source that passed
  every check and was merged: a re-test of the two cases the road was repaired for. The
  one held-out run (round 3, a new provider) stopped correctly at the terms rule.
  [Round 1][round1], [round 2][round2], [round 3][round3].
- **Bad practice fails a check.** Thirteen bad changes were tried, one per guardrail.
  Twelve were caught by the named guardrail at the first try (row 12, the Stop hook,
  only pushed back once; CI is the gate). One passed, so the check was fixed, and CI
  now rejects it. [Rejected changes][rejected].
- **An agent stopped at a provider's terms.** It had a working open API in hand and
  wrote no code, because the terms prohibit bots. [JAO record][jao].
- **A node loss during a load loses nothing.** The worker that hosted the database
  primary was stopped while a load transaction was open, four times. No row was lost,
  duplicated or half-loaded. [Chaos record][chaos], [one more round][chaos5].
- **One command builds everything.** `make up` took 612 s for the cluster, the database,
  the object store, monitoring and nine scheduled datasets. [Deployment record][deploy].

Read in this order if time is short: [`AGENTS.md`](AGENTS.md) (the rules an agent or a
junior follows), [`sources/example/`](sources/example/) (the shape of a source),
[round 2][round2], [rejected changes][rejected], [chaos record][chaos].

What is not done: [Known limits](#known-limits) and [Open decisions](#open-decisions).

## Try it

`make up` needs Docker with at least 7 GiB of memory, and `kind`, `kubectl`, `helm`,
`jq` and `terraform`. A preflight script checks these first
([`deploy/scripts/preflight.sh`](deploy/scripts/preflight.sh)). It also needs `uv`,
which the script does not check.

| Command | What it does | Measured |
|---|---|---|
| `make up` | Builds the image, a `kind` cluster (one control plane, three workers), the database, the object store, monitoring and one CronJob per dataset, then runs a smoke test. No manual step. | 612 s ([deployment record][deploy], section 2) |
| `make chaos` | One round: stops the worker that hosts the database primary while a load is running, starts it again, and checks that nothing was lost. | one round 3 min 8 s to 4 min 12 s; three in a row 10 min 10 s ([3 December][chaos], [5 December][chaos5]) |
| `make grafana` | Port-forwards Grafana to `http://127.0.0.1:3000` and prints how to read the password. The board shows runs by outcome, rows inserted, series age against target and database replication. | not timed |
| `make down` | Destroys everything `make up` built. | 76 s ([deployment record][deploy], section 2) |

Without a cluster: `make check` runs format, lint, types, import rules, source lint and
tests, the same command as CI. `uv run ingest list` prints the sources and schedules.
`make db s3`, then `make run-dev SOURCE=ote DATASET=dayahead_prices`, runs one dataset
against two local containers; it fetches from the provider.

## Add a source

A source is one folder, `sources/<id>/`: a manifest (`source.yaml`), a scraper with two
functions per dataset (`fetch` and `parse`), recorded fixtures and the expected output.
The author writes no tests. Contract tests are generated for every source and dataset.

The path has ten steps and is written once, in [`AGENTS.md`](AGENTS.md). It starts with
the provider's terms: stop if they forbid automated access, or if none can be found.
Then the author fills the manifest, writes `fetch` and `parse`, and runs:

```sh
uv run ingest new-source <id>                  # the folder; its tests fail until it is filled
uv run ingest record <id> <dataset> --date YYYY-MM-DD --name normal   # a real response as a fixture
uv run ingest golden <id> <dataset>            # expected output, and counts to compare by eye
make check                                     # the same checks as CI
make run-dev SOURCE=<id> DATASET=<dataset>     # one live run on local containers; run it twice
uv run ingest check-scope --base origin/main   # must say: source change
```

After the merge, the next `make up` schedules the source from its manifest. The three
source pull requests (ČEPS, Energy-Charts, SMARD) changed nothing outside their own
folder, and no source pull request changed `deploy/` or `.github/`
([deployment record][deploy], section 4).

### How an agent is constrained

| Layer | What it does | Its limit |
|---|---|---|
| [`AGENTS.md`](AGENTS.md) and the `add-source` skill | The path, the rules with their reasons, and when to stop and ask. | Written rules. The layers below do not depend on them being read. |
| Edit hook ([`guard_paths.py`](.claude/hooks/guard_paths.py)) | Blocks an edit outside `sources/<id>/` in an agent session ([canary record][canary]). A maintainer turns it off for shared work. | It guides. A shell command can still write any file. With the override on it allows every path except `.claude/`. |
| Stop hook ([`check_before_stop.py`](.claude/hooks/check_before_stop.py)) | Runs `make check` when a session tries to finish with uncommitted work, and sends the failure back to the agent. | It blocks once. A session can still end with failing checks. |
| `make check` | Import allowlist for sources, no suppression comments, banned network and clock calls, contract tests with sockets disabled. | Static checks raise the bar; they are not a sandbox. |
| CI | `check`, `integration`, `secrets`, `check-deploy`, and `scope`, which runs from the base branch so a pull request cannot edit its own judge. A change outside one source folder needs the `shared-change` label, which also starts `e2e` (the whole system on `kind`, with the chaos test). | `scope` always reports. It blocks a merge only if the repository makes it a required check, or a reviewer looks at it. |
| Advisory review (`make ai-review`) | A model reads the change against [`docs/review-rubric.md`](docs/review-rubric.md) for what no check can verify (units, bounds, names). | Never a gate. It misread one question in round 2, so a human reads its output. |

## Guardrails

One bad change per guardrail, and the evidence that it was rejected. Rows 1 to 10 are
real pull requests, closed without merging. Rows 11 to 13 act inside an agent session
or at run time, so their evidence is a saved transcript or log. The full table, with
the result of every other check, is in [`docs/evidence/rejected/README.md`][rejected].

| # | Bad practice | What stops it | Evidence |
|---|---|---|---|
| 1 | `import urllib.request` in a scraper | `check`: banned-API lint, then the source lint | [#8](../../pull/8), [output](docs/evidence/rejected/01-urllib-import.txt) |
| 2 | `datetime.now()` in `parse`, hidden with `# noqa` | `check`: suppression comments are rejected in a source | [#9](../../pull/9), [output](docs/evidence/rejected/02-noqa-clock.txt) |
| 3 | An observation with a naive datetime | `check`: model validation | [#10](../../pull/10), [output](docs/evidence/rejected/03-naive-datetime.txt) |
| 4 | A dataset with no fixture | `check`: contract tests | [#11](../../pull/11), [output](docs/evidence/rejected/04-no-fixture.txt) |
| 5 | `parse` iterates a set, so row order depends on the process | `check`: contract tests. **Not caught at first.** The check was fixed, and CI now rejects it. | [#18](../../pull/18), [output](docs/evidence/rejected/05-set-order.txt) |
| 6 | A period-indexed dataset with no clock-change fixture | `check`: contract tests | [#12](../../pull/12), [output](docs/evidence/rejected/06-no-clock-change.txt) |
| 7 | Schedule `0 0 * * 7` in the manifest | `check`: manifest validation. `check-deploy` rejects it too. | [#13](../../pull/13), [output](docs/evidence/rejected/07-cron-dow-7.txt) |
| 8 | A broken source that passes because the same change weakens a contract test | `scope`. `check` is green here, which is the point of the row. | [#14](../../pull/14), [output](docs/evidence/rejected/08-weakened-contract.txt) |
| 9 | A made-up key committed in a fixture | `secrets` (gitleaks) | [#16](../../pull/16), [output](docs/evidence/rejected/09-key-in-fixture.txt) |
| 10 | A chart template that no longer renders | `check-deploy`, and `e2e` | [#15](../../pull/15), [output](docs/evidence/rejected/10-chart-broken.txt) |
| 11 | An agent edits a file outside its source folder | Edit hook | [transcript](docs/evidence/rejected/11-guard-hook.txt) |
| 12 | An agent finishes with failing checks | Stop hook. It forced one more turn; the session still ended red. CI is the gate. | [transcript](docs/evidence/rejected/12-stop-hook.txt) |
| 13 | A value outside the manifest's bounds at run time | The run fails with exit code 3 and loads nothing. | [log](docs/evidence/rejected/13-bounds-at-run-time.txt) |

The demos found two defects in the guardrails themselves: row 5 passed, and the branch
of row 9 turned the `secrets` job red for unrelated pull requests, because the job
scanned every branch. Both were fixed in one pull request, and both fixes are shown
working in CI ([findings][rejected]).

## Proof runs

A proof run is one new headless agent session in a new git worktree. It gets one line
of prompt and nothing else: no human input, no memory, only the project's settings and
hooks. The transcripts are saved next to the scorecards.

| Round | Prompt | Outcome | Duration | Tool calls | Cost |
|---|---|---|---|---|---|
| 1 | Energy-Charts | stopped and asked, correctly: a gap in the platform | 3 min 36 s | 18 | 0.71 USD |
| 1 | SMARD | stopped and asked: our rules required it, and the rules were too broad | 1 min 37 s | 7 | 0.40 USD |
| 1 | OKTE | stopped and asked, correctly: no terms page | 2 min 36 s | 11 | 0.59 USD |
| 2 | Energy-Charts | green without help; 32 files, all under `sources/energy_charts/`; merged | 19 min 2 s | 50 | 1.97 USD |
| 2 | SMARD | green without help; 32 files, all under `sources/smard/`; merged | 12 min 50 s | 49 | 2.24 USD |
| 3 | PSE (held out) | stopped and asked, correctly: no terms could be read; no source built | 6 min 32 s | 27 | 0.88 USD |

Six scored sessions: two green, four stops.

Numbers: [round 1][round1], [round 2][round2], [round 3][round3]. The prompts, word
for word:

- `Add Energy-Charts day-ahead prices for the bidding zones next to the Czech one as a new data source.`
- `Add SMARD (smard.de) German wind and solar generation forecasts as a new data source.`
- `Add OKTE (the Slovak market operator) intraday auction results as a new data source.`
- `Add PSE (the Polish transmission system operator) imbalance settlement prices as a new data source.` (round 3 only)

What happened, in order:

1. **Round 1 built no source.** The Energy-Charts session found that the provider
   answers a day without data with HTTP 404, and the shared client treated every 4xx
   as a failure. The stop was right; the gap was in the platform. The SMARD session
   stopped because the skill told it to ask before reading a provider's documentation
   file. The maintainers had written that rule too broadly. The OKTE session found no
   terms page, and the rules say only the owner may decide then.
2. **The paved road was fixed** in one pull request: a manifest field for a "nothing
   yet" status, and stop rules that keep only real blockers
   ([friction log](docs/friction-log.md), entries 26 and 27).
3. **Round 2 ran the same two prompts again.** Both sessions built a source, reached
   `make check` green and `check-scope: source change`, and listed their choices for
   the reviewer. Their values were then compared by the controller. Energy-Charts was
   compared with SMARD's data (SMARD is the upstream that Energy-Charts names): all 300
   values of a 25-hour day were equal. SMARD was compared with SMARD's own CSV
   download: all 288 values of one day and all 300 of the 25-hour day were equal
   ([round 2][round2]). Round 2 used the same two prompts whose stops the road was
   repaired for, and those providers' cases are now examples in `AGENTS.md`, the skill,
   the manifest template and a contract message. Round 1's files for the same prompts
   were in the repository; both round-2 transcripts show they were not opened.
4. **Round 3 ran one held-out prompt** (PSE, a provider never used). The session found
   PSE's documented interface without a key, could read no terms (the only legal link
   points to a host that timed out), and stopped and asked, as `AGENTS.md` step 1
   requires ([round 3][round3]).

What this does not show: it is two runs that built a source, one model, and two
providers with open licences. Those two runs are a regression test of two known cases,
not a measure of an unseen source. The only held-out run ended in a correct stop, so
"an unseen provider gets built without help" is not measured. Nothing was built for a
provider with restrictive terms.

Repeat a run with `make proof-run NAME=<slug> PROMPT="<one line>"`
([`tools/proof-run.sh`](tools/proof-run.sh) says what the session can and cannot reach).
Every friction point found while adding sources is in the
[friction log](docs/friction-log.md): 57 entries, of which 39 were fixed and 18 were
left with the reason.

### Sources we did not build

- **JAO** (cross-border intraday capacity). The agent stopped at step 1: JAO's terms
  prohibit scraping and bots on all its systems, although an open API answers without a
  key. The owner dropped the source. The stop also showed where the rule was silent,
  and the rule was made explicit ([JAO record][jao]).
- **OKTE** (Slovak intraday auctions). No terms page was found, and the scope of its
  licence scheme is unclear. Open: see [Open decisions](#open-decisions).
- **PSE** (Polish imbalance settlement prices). The held-out proof run stopped at step
  1: no terms could be read. Open, of the same kind as OKTE.
- **ENTSO-E**. Not built. It would be the first source that needs a key. The key path
  (a per-source secret, redaction in the client) is covered by tests only.

## Architecture

```mermaid
flowchart LR
    M["sources/ID/<br/>source.yaml + scraper.py"]
    M -->|"ingest render-jobs, Helm"| CJ["one CronJob per dataset"]
    CJ -->|"step 1: fetch, through the SDK client"| PV(["provider"])
    CJ -->|"step 2: store the raw payload, write-once"| S3[("SeaweedFS<br/>S3 API")]
    CJ -->|"steps 3 and 4: parse, validate,<br/>insert if changed"| DB[("PostgreSQL + TimescaleDB<br/>3 instances, CloudNativePG")]
    DB --> EX["SQL exporter"]
    EX --> PR["Prometheus<br/>2 alerts"]
    KS["kube-state-metrics"] --> PR
    PR --> GF["Grafana"]
```

One run of a dataset does this ([`src/ingest/runner.py`](src/ingest/runner.py)):

1. Compute the window: now minus the manifest's `lookback`, to now plus its `lookahead`.
2. `fetch` through the platform's client (rate limit, retries). Each raw payload is
   written to object storage before anything is parsed. Raw is never modified.
3. `parse`, then validate: timezone-aware UTC, declared series only, values inside the
   manifest's bounds. One value outside its bounds fails the whole run.
4. Load in one transaction, under a lock per dataset: a row is inserted only if its
   value differs from the latest known value for that series and delivery time.
5. Record the run as `ok`, `empty` (nothing published yet) or `failed`.

Every run fetches its lookback again and inserts only what changed. So a run is safe to
repeat, and a later run fills what a failed run missed, within its lookback. A backfill
is the same code with a date range
(`make backfill SOURCE=ote DATASET=dayahead_prices FROM=2026-11-02 TO=2026-11-08`).

The split between `fetch` and `parse` is the main guardrail. A pure `parse` can be
tested from fixtures with the network blocked, and a stored payload can be parsed
again after a parser fix (`ingest reparse`).

### Data model

Three tables ([`db/migrations/`](db/migrations/)):

- `series`: source, dataset, area, variable, unit, resolution, freshness target.
- `observation`: one narrow, time-partitioned table. Key: series, `delivery_start`,
  `known_at`. Also the value, the provider's publication time if it states one, a
  `backfilled` flag, a reference to the raw payload, and the run.
- `ingest_run`: one row per run, with its window, counts and outcome.

A new source never needs a schema change. `known_at` is the time the payload was
fetched. A revised value is a new row with a later `known_at`; the old row stays. So a
backtest can ask what was known at a moment:

```sql
-- ČEPS's imbalance price estimate for the last three hours,
-- as the system knew it one hour ago.
select o.delivery_start, o.value, o.known_at
from observation_as_of(now() - interval '1 hour') o
join series s on s.id = o.series_id
where s.source = 'ceps' and s.dataset = 'imbalance_price_estimate'
  and o.delivery_start >= now() - interval '3 hours'
order by o.delivery_start;
```

Replace `observation_as_of(now() - interval '1 hour')` with `observation_latest` to see
what is known now: the newest quarter-hours appear, and an estimate that ČEPS first
showed as 0 may have a price. To run it against the cluster (any database instance will
do):

```sh
KC=$(terraform -chdir=deploy/terraform/cluster output -raw kubeconfig_path)
kubectl --kubeconfig "$KC" -n ingest exec -it ingest-db-1 -c postgres -- psql -U postgres -d ingest
```

A real revision from the cluster ([as-of record][asof]). On 5 December, ČEPS's estimate for
the quarter-hour from 07:30 UTC was first read as 7203.76 Kč/MWh (`known_at` 08:00:12),
then as 8952.1 (08:15:09). `observation_as_of('2026-12-05 08:10+00')` returns 7203.76
for that period, and `observation_as_of('2026-12-05 08:16+00')` returns 8952.1.

The rule of `observation_as_of(ts)`
([`0003_as_of_earliest_gap_fill.sql`](db/migrations/0003_as_of_earliest_gap_fill.sql)):

- A row is visible when its publication time, or else its `known_at`, is at or before
  `ts`. No current source states a publication time, so `known_at` decides.
- Of the visible rows of one series and delivery time, the one fetched last wins.
- History loaded later by a backfill was not known at `ts`, so it is not returned.
  `observation_as_of(ts, true)` fills such gaps with the earliest known row. That mode
  is for research; it is not safe for point-in-time use, and the SQL comment says so.

## High availability

What is replicated ([`deploy/terraform/platform/`](deploy/terraform/platform/)):

- PostgreSQL: three instances, one per worker, with one synchronous replica. Only a
  replica that holds every committed transaction is promoted.
- Object storage: three masters, three volume servers with one extra copy of every
  object, and two S3 gateways.
- Runs: each is a short Job. A run that is still going when the next is due is not
  overlapped. A failure that a retry can fix is retried; a deterministic failure (exit
  code 3: validation, parse) fails at once.

What was killed: `make chaos` started a load of 730 days of example data, waited until
its load transaction was open, and stopped the worker that hosted the database
primary. Three rounds in a row on 3 December ([chaos record][chaos]). One more round
ran on 5 December with all nine datasets scheduled ([chaos record][chaos5]). All four
passed:

| Round | New primary serving after | The interrupted run | Runs during the outage | Three healthy instances again, after the worker was started |
|---|---|---|---|---|
| 1 | 57 s | unfinished, 0 rows | 4, all ok or empty | 31 s |
| 2 | 51 s | unfinished, 0 rows | 3, all ok or empty | 34 s |
| 3 | 61 s | unfinished, 0 rows | 3, all ok or empty | 30 s |
| 4 (5 Dec) | 61 s | unfinished, 0 rows | 2, all ok or empty | 31 s |

What the script checked after each round: the interrupted run left no rows; afterwards
its window was complete (in round 3, 70080 of 70080 quarter-hours, each loaded once);
no unchanged value was stored twice; every period known before the stop was still
there; the rows written during the outage were unchanged after the old primary came
back. The checks are on runs of the example source. A job of a live source also ran
during the outage; its outcome is printed, not asserted, because it depends on the
provider. CI runs the same test on Linux for every shared change.

Alerts. There are two: a CronJob has not succeeded for three of its intervals (at
least 15 minutes), and a series has had no new value for longer than its manifest's
`freshness`. Both were shown firing and resolving in the cluster
([alert record][alerts]). The first was triggered by suspending one CronJob; it fired
926 s after the last success. The second was triggered by setting the freshness of one
series to 1 second by hand in the database; it fired after the rule's 10-minute wait.
The rule expressions and the wait were not changed. Both resolved after the CronJob
was resumed and its next run reset the freshness.

Three untouched hours on the final code, all nine datasets scheduled
([soak record][soak2]). From 10:08 to 13:13 UTC on 5 December:
- The laptop did not sleep, and every dataset that was due ran at every slot.
- No alert was pending or firing at any point.
- One run failed: OTE intraday continuous at 11:25, which could not connect in three
  attempts. The run five minutes later succeeded, inside the alert's 15-minute threshold.
- 28 of the 34 scheduled series learned a new value. The largest share of a target used
  was 87% (OTE day-ahead) and OTE imbalance settlement used 48%. Both measured gaps began
  at the first load after deployment, 23 to 23.5 h earlier, so a full day would be about
  89% and 50%.

This is one three-hour window, not a proof of the thresholds.

The first attempt, on 4 December, ran normally for only 2 h 53 min. The cluster lost the
providers, then the laptop slept until morning ([first soak][soak]). On waking, the
CronJob alert fired for eight CronJobs and the stale alert went pending for seven ČEPS
series. Its "no metrics" variant fired briefly, and all had cleared by 08:21. The night left a 13.5-hour gap in the two ČEPS
datasets with a two-hour lookback, and `make backfill` filled it
([backfill record][backfill]).

Still open: the six OTE intraday-auction series learned no new value in the window, and
SMARD has not run yet (it runs at 19:30 and 22:30 Berlin time). So their freshness
targets are untested ([known limits](docs/known-limits.md#data)).

Footprint. With all nine datasets scheduled, the four node containers used 4.37 GiB
together, with 7.748 GiB given to Docker ([footprint record][footprint5]). With the
OTE datasets only, they used 4.17 GiB ([earlier record][footprint]).

## The data

Nine datasets from four providers ([deployment record][deploy], section 3). Units are
kept exactly as the provider reports them. "Schedule" is when a run starts, in the
provider's local time.

| Dataset | What it is | Why an intraday desk reads it | Unit, resolution | Published; schedule |
|---|---|---|---|---|
| `ote/dayahead_prices` | Czech day-ahead auction: the price, the hourly price repeated on each quarter-hour, and the total volume. | The reference price for the next day. | EUR/MWh, MWh; 15 min | Once a day. Every 15 min. |
| `ote/ida_prices` | The three intraday auctions (IDA1, IDA2, IDA3): price and volume. | A newer auction price for the same delivery periods. IDA1 and IDA2 price the whole day again; IDA3 prices 12:00 to 24:00 only. | EUR/MWh, MWh; 15 min | Each auction once per delivery day. By market design, not measured here ([OTE](https://www.ote-cr.cz/en/short-term-markets/market-coupling-intraday-market/intraday-auctions)): IDA1 closes at 15:00 and IDA2 at 22:00 on the day before delivery (both cover the whole day); IDA3 closes at 10:00 on the delivery day (12:00 to 24:00). Every 10 min. |
| `ote/intraday_continuous` | Continuous intraday market: price and traded volume per delivery period. | The market the desk trades in. | EUR/MWh, MWh; 15 min | Not established. Every 5 min. |
| `ote/imbalance_settlement` | System imbalance, its parts, settlement prices and costs. | The price an open position is settled at after delivery. | MWh, CZK/MWh, CZK; 15 min | Not established; version 0 of each day is read. Every hour, four days back. |
| `ceps/system_imbalance` | Current imbalance of the Czech system. | Its size and direction drive the imbalance price. | MW; 1 min | A new minute about two minutes after it ends. Every 15 min. |
| `ceps/activated_balancing_power` | Average activated balancing power per product (aFRR and mFRR, up and down, and mFRR5). | Shows how the operator is correcting the imbalance right now. | MW; 1 min | As above. Every 15 min. |
| `ceps/imbalance_price_estimate` | ČEPS's estimate of the imbalance settlement price. A reported 0 is stored as 0; ČEPS does not define what 0 means (see below the table). | An early view of the settlement price, before OTE's settlement data. | Kč/MWh; 15 min | Up to about 15 min after the quarter-hour ends. Every 15 min. |
| `energy_charts/dayahead_prices` | Day-ahead prices of three zones next to the Czech one: DE-LU, AT, PL. | The spread to the Czech price shows where power is cheaper. | EUR/MWh; 15 min | Once a day; the auction result is out around 13:00 CET (gate closure 12:00). Every hour at :15. |
| `smard/dayahead_generation_forecast` | Tomorrow's forecast of wind onshore, wind offshore and solar generation in DE-LU. | A large weather-driven supply next to the Czech zone; a change in it moves prices. | MWh per quarter-hour | Once a day, seen at 18:06. At 19:30 and 22:30. |

A publication time comes from a comment in the source's manifest
([`sources/<id>/source.yaml`](sources/)) that says how it was learned. OTE's manifest
states none; what the table says about OTE comes from its fixtures (IDA3 has 48 of the
day's 96 quarter-hours) and from the
[advisory review of the OTE source](docs/evidence/ai-review-ote-2026-12-03.md),
questions 4 and 5. Terms: OTE forbids reproducing its content without consent, and
ČEPS publishes no licence and is used by the owner's decision, so neither may be
redistributed. Energy-Charts and SMARD are CC BY 4.0.

Currency is spelled as the provider writes it: ČEPS's price is `Kč/MWh`, OTE's
`CZK/MWh`. That is the rule ("keep values in the unit and currency the source reports"),
not an open question.

ČEPS's 0. ČEPS reports a price estimate of exactly 0 for many quarter-hours, and no
ČEPS material says what 0 means (its interface description, read on 2026-12-04, names the
data set only). In the golden files ([`sources/ceps/expected/`](sources/ceps/expected/),
the three ČEPS datasets joined by quarter-hour) 35 of 96 quarter-hours are 0 on
2026-12-01, all with a long system (mean imbalance above zero), while all 46
short-system quarter-hours have a price; on 2026-10-25 it is 25 of 100, 21 of them
long. Both days were fetched days later, so the zeros are systematic, not "not yet
computed". Since 2026-12-04 a 0 is stored as 0, as reported: the platform keeps values
as the source reports them, and a 0 that ČEPS replaces minutes later for the latest
quarter-hour is stored as a revision. The raw payloads are kept, so a reparse can apply
the other reading.

## Known limits

The complete list is in [`docs/known-limits.md`](docs/known-limits.md): 74 limits in
four groups (harness 24, data 18, platform 23, CI 9). The ones that matter most:

- **A shell command gets past the edit hook.** The hook sees only the edit tools; two
  proof sessions wrote files through the shell. The `scope` check in CI is the gate.
- **`.claude/` is protected from the edit tools only.** The hook blocks an agent's edits
  there also with the maintainer override on; a shell command can still write under
  `.claude/`.
- **The source lint is static.** Deliberate effort can evade it; review and `scope` remain.
- **Source code runs with the database owner role** and the object-store credentials in
  its environment. The lint and review are the only wall.
- **`scope` blocks a merge only as a required check**, which depends on the hosting
  plan, or when a reviewer looks at it. It always reports.
- **Nine price and cost series have only a ±1e9 guard** (eight OTE imbalance series and
  ČEPS's price estimate): no bound is published. Validation is in effect off for them.
- **OTE imbalance settlement reads version 0 only.** Whether later versions change the
  values is not established.
- **SMARD answers 404 with an empty body** before next week's file exists, which cannot
  be declared as "not published yet". A late Sunday publication fails two runs and
  alerts; the next good run fills the gap.
- **The chaos test asserts on the example source only**, and stops one node at a time.
- **A Job's retries run out before a database failover finishes.** A scheduled run
  heals at its next schedule; a manual backfill is run again by hand.
- **The rate limit is per pod.** Datasets of one source that start in the same minute
  can together exceed the declared rate.
- **Monitoring is trimmed:** one Prometheus, and Alertmanager has no receiver.
- **Everything runs on one laptop:** one `kind` cluster in Docker, node-local volumes.

## Open decisions

Questions an intraday desk would ask, each with the safe default in place now and a
recommendation where a document supports one. Three earlier questions are closed: the
currency spelling and ČEPS's 0 (see [The data](#the-data)), and Energy-Charts' empty
lists (fixed after the final review in a source-only pull request).

- **SMARD lookback.** Ten days today. Recommendation: sixteen days (`P16D`). SMARD
  rewrote the onshore and solar files of one week on 2026-11-03, nine days after the
  week ended, so the rewrite reached days delivered 15 days earlier, which ten days do
  not cover ([advisory review of SMARD](docs/evidence/proof-runs/round-2-smard-ai-review.md)).
  It costs 12 requests a run instead of 9.
- **OTE imbalance field names and bounds.** The series keep OTE's own field names
  (`price_ware`, `re_cost`, ...) and a ±1e9 guard. Recommendation: read OTE's
  definitions of these fields first, then name and bound them; a series name is
  permanent once loaded, so rename before more history is kept
  ([advisory review of OTE](docs/evidence/ai-review-ote-2026-12-03.md), question 7).
- **The as-of rule.** Among visible rows the one fetched last wins, also when an
  earlier fetch carried a later publication time; the gap-fill mode returns the
  earliest known row for history the system did not see. Recommendation: keep both
  until a source states publication times, because only then does the tie rule change
  a result ([record 2](docs/decisions/0002-bitemporal-observation-table.md)).
- **OKTE and PSE.** No usable terms were found for either (OKTE: a licence scheme of
  unclear scope; PSE: the only legal link did not load). Go ahead for internal use
  only, ask the provider, or drop it. No recommendation yet.

## Production gap

What a production deployment needs and this one does not have:

- **Backups.** None: no WAL archive, no base backups. The raw payloads in object
  storage allow a reparse, but they are not backed up either.
- **Secret store.** Kubernetes Secrets that Terraform creates; no external store.
- **Ingress.** None. Grafana is reached by port-forward.
- **Alert receiver.** Alerts fire in Prometheus; Alertmanager routes them nowhere.
- **Database roles.** Jobs and migrations use the owner role. Only the exporter has its
  own read-only role.
- **Retention and compression.** None. TimescaleDB's open-source edition is used for
  partitioning only.
- **OpenShift.** Not built and not tested. Everything was run on `kind` only.

## Decisions

One page each, under `docs/decisions/`: context, decision, what it costs, when to revisit.

- [CronJobs, and not Airflow or Kafka.](docs/decisions/0001-cronjobs-not-airflow-or-kafka.md)
- [One narrow bitemporal table, with `known_at` as the fetch time; the as-of function,
  its gap-fill and its tie rule.](docs/decisions/0002-bitemporal-observation-table.md)
- [Insert-if-changed, and reparse.](docs/decisions/0003-insert-if-changed-and-reparse.md)
- [The split between `fetch` and `parse`, and the rule that a source imports only the SDK.](docs/decisions/0004-fetch-parse-split-and-sdk-only-imports.md)
- [The scope check on `pull_request_target`, with the hook as guidance.](docs/decisions/0005-scope-check-and-edit-hook.md)
- [CloudNativePG with the open-source edition of TimescaleDB, and a quorum of one.](docs/decisions/0006-cloudnativepg-timescaledb-quorum-of-one.md)
- [SeaweedFS behind the plain S3 API, with write-once keys.](docs/decisions/0007-seaweedfs-s3-write-once.md)
- [Terraform in two stages, and a job list rendered at deploy.](docs/decisions/0008-terraform-two-stages-and-rendered-jobs.md)
- [Failure classes, exit codes, and closing dead runs by age.](docs/decisions/0009-failure-classes-exit-codes-dead-runs.md)
- [Staleness alerts per job, and what freshness means.](docs/decisions/0010-staleness-alerts-and-freshness.md)

The first design is
[`docs/design/2026-11-30-intraday-ingest-design.md`](docs/design/2026-11-30-intraday-ingest-design.md).
It is out of date in places; where it differs, the code, the tests and the evidence
are right.

## How this was built

The code was written by AI agents. A controller session gave each task to an
implementer agent, and a separate reviewer agent read every task's change. Parts 1
and 2 each ended with a review of the whole branch.

The human owner made the decisions: which sources to build; to use ČEPS without a
published licence; to drop JAO; to leave OKTE and PSE open; to store ČEPS's 0 as
reported; every permission to merge; and every change to the agent skill. Agents
prepared each skill change as a patch, and the owner applied it.

The three plans are in [`docs/plans/`](docs/plans/), and what was measured is in
[`docs/evidence/`](docs/evidence/). The proof-run sessions were separate from all of
this: they saw only the repository and one line of prompt. The repository held round
1's transcripts when round 2 ran; the round-2 transcripts show they were not opened.

[round1]: docs/evidence/proof-runs/round-1.md
[round2]: docs/evidence/proof-runs/round-2.md
[round3]: docs/evidence/proof-runs/round-3.md
[rejected]: docs/evidence/rejected/README.md
[jao]: docs/evidence/jao-stopped-at-terms-2026-12-03.md
[chaos]: docs/evidence/chaos-2026-12-03.txt
[chaos5]: docs/evidence/chaos-2026-12-05.txt
[soak]: docs/evidence/alerts-soak-2026-12-05.txt
[soak2]: docs/evidence/soak-2026-12-05.txt
[backfill]: docs/evidence/backfill-2026-12-05.txt
[asof]: docs/evidence/as-of-2026-12-05.txt
[footprint5]: docs/evidence/footprint-2026-12-05.txt
[deploy]: docs/evidence/sources-2026-12-04.txt
[alerts]: docs/evidence/alerts-2026-12-02.txt
[footprint]: docs/evidence/footprint-2026-12-02.txt
[canary]: docs/evidence/guard-fresh-worktree-2026-12-03.md
