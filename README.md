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
  every check and was merged. [Round 1][round1], [round 2][round2].
- **Bad practice fails a check.** Thirteen bad changes were tried, one per guardrail.
  Twelve were caught by the named guardrail at the first try. One passed, so the check
  was fixed, and CI now rejects it. [Rejected changes][rejected].
- **An agent stopped at a provider's terms.** It had a working open API in hand and
  wrote no code, because the terms prohibit bots. [JAO record][jao].
- **A node loss during a load loses nothing.** The worker that hosted the database
  primary was stopped while a load transaction was open, three times. No row was lost,
  duplicated or half-loaded. [Chaos record][chaos].
- **One command builds everything.** `make up` took 612 s for the cluster, the database,
  the object store, monitoring and nine scheduled datasets. [Deployment record][deploy].

Read in this order if time is short: [`AGENTS.md`](AGENTS.md) (the rules an agent or a
junior follows), [`sources/example/`](sources/example/) (the shape of a source),
[round 2][round2], [rejected changes][rejected], [chaos record][chaos].

What is not done is listed under [Known limits](#known-limits) and
[Open decisions](#open-decisions).

## Try it

`make up` needs Docker with at least 7 GiB of memory, and `kind`, `kubectl`, `helm`,
`jq`, `terraform` and `uv`. It checks the tools and the memory first
([`deploy/scripts/preflight.sh`](deploy/scripts/preflight.sh)).

| Command | What it does | Measured |
|---|---|---|
| `make up` | Builds the image, a `kind` cluster (one control plane, three workers), the database, the object store, monitoring and one CronJob per dataset, then runs a smoke test. No manual step. | 612 s ([deployment record][deploy], section 2) |
| `make chaos` | Stops the worker that hosts the database primary while a load is running, starts it again, and checks that nothing was lost. | three rounds in 10 min 10 s ([chaos record][chaos]) <!-- 7b: update from the chaos evidence file of 2026-12-04 --> |
| `make grafana` | Port-forwards Grafana to `http://127.0.0.1:3000` and prints how to read the password. The board shows runs by outcome, rows inserted, series age against target and database replication. | not timed |
| `make down` | Destroys everything `make up` built. | 76 s ([deployment record][deploy], section 2) |

Without a cluster:

- `make check` runs format, lint, types, import rules, source lint and tests. CI runs
  the same command.
- `uv run ingest list` prints the sources and schedules.
- `make db s3`, then `make run-dev SOURCE=ote DATASET=dayahead_prices`, runs one dataset
  against two local containers. It fetches from the provider.

## Add a source

A source is one folder, `sources/<id>/`: a manifest (`source.yaml`), a scraper with two
functions per dataset (`fetch` and `parse`), recorded fixtures and the expected output.
The author writes no tests. Contract tests are generated for every source and dataset.

The path has ten steps and is written once, in [`AGENTS.md`](AGENTS.md). In short:

1. Read the provider's terms. Stop if they forbid automated access, or if there are none.
2. `uv run ingest new-source <id>` creates the folder. Its tests fail until it is filled.
3. Fill the manifest: terms, rate limit, schedule, freshness, and one series per area
   and variable with unit and bounds.
4. Write `fetch`, using only the client it is given.
5. `uv run ingest record <id> <dataset> --date YYYY-MM-DD --name normal` records a real
   response. Also a future day, and a clock-change day where the contract asks for one.
6. Write `parse`: bytes in, observations out, no network and no clock.
7. `uv run ingest golden <id> <dataset>` writes the expected output and prints counts to
   compare by eye with the provider's website.
8. `make check`, then `make run-dev SOURCE=<id> DATASET=<dataset>` twice.
9. `uv run ingest check-scope --base origin/main` must say `source change`.
10. Open a pull request with the template.

After the merge, the next `make up` schedules the source from its manifest. The three
source pull requests (ČEPS, Energy-Charts, SMARD) changed nothing outside their own
folder, and no source pull request changed `deploy/` or `.github/`
([deployment record][deploy], section 4).

### How an agent is constrained

| Layer | What it does | Its limit |
|---|---|---|
| [`AGENTS.md`](AGENTS.md) and the `add-source` skill | The path, the rules with their reasons, and when to stop and ask. | Written rules. The layers below do not depend on them being read. |
| Edit hook ([`guard_paths.py`](.claude/hooks/guard_paths.py)) | Blocks an edit outside `sources/<id>/` in an agent session ([canary record][canary]). A maintainer turns it off for shared work in a file the hook never lets an agent write. | It guides. A shell command can still write any file. |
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
| 1 | `import urllib.request` in a scraper | `check`: banned-API lint, then the source lint | [#8][pr8], [output](docs/evidence/rejected/01-urllib-import.txt) |
| 2 | `datetime.now()` in `parse`, hidden with `# noqa` | `check`: suppression comments are rejected in a source | [#9][pr9], [output](docs/evidence/rejected/02-noqa-clock.txt) |
| 3 | An observation with a naive datetime | `check`: model validation | [#10][pr10], [output](docs/evidence/rejected/03-naive-datetime.txt) |
| 4 | A dataset with no fixture | `check`: contract tests | [#11][pr11], [output](docs/evidence/rejected/04-no-fixture.txt) |
| 5 | `parse` iterates a set, so row order depends on the process | `check`: contract tests. **Not caught at first.** The check was fixed, and CI now rejects it. | [#18][pr18], [output](docs/evidence/rejected/05-set-order.txt) |
| 6 | A period-indexed dataset with no clock-change fixture | `check`: contract tests | [#12][pr12], [output](docs/evidence/rejected/06-no-clock-change.txt) |
| 7 | Schedule `0 0 * * 7` in the manifest | `check`: manifest validation. `check-deploy` rejects it too. | [#13][pr13], [output](docs/evidence/rejected/07-cron-dow-7.txt) |
| 8 | A broken source that passes because the same change weakens a contract test | `scope`. `check` is green here, which is the point of the row. | [#14][pr14], [output](docs/evidence/rejected/08-weakened-contract.txt) |
| 9 | A made-up key committed in a fixture | `secrets` (gitleaks) | [#16][pr16], [output](docs/evidence/rejected/09-key-in-fixture.txt) |
| 10 | A chart template that no longer renders | `check-deploy`, and `e2e` | [#15][pr15], [output](docs/evidence/rejected/10-chart-broken.txt) |
| 11 | An agent edits a file outside its source folder | Edit hook | [transcript](docs/evidence/rejected/11-guard-hook.txt) |
| 12 | An agent finishes with failing checks | Stop hook. It forced one more turn; the session still ended red. CI is the gate. | [transcript](docs/evidence/rejected/12-stop-hook.txt) |
| 13 | A value outside the manifest's bounds at run time | The run fails with exit code 3 and loads nothing. | [log](docs/evidence/rejected/13-bounds-at-run-time.txt) |

The demos found two defects in the guardrails themselves. Row 5 passed, because the
determinism check compared two calls in one process. And the branch of row 9 turned
the `secrets` job red for unrelated pull requests, because the job scanned every
branch. Both were fixed in one pull request, and both fixes are shown working in CI
([findings][rejected]).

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

Numbers: [round 1][round1], [round 2][round2]. The prompts, word for word, in both
rounds:

- `Add Energy-Charts day-ahead prices for the bidding zones next to the Czech one as a new data source.`
- `Add SMARD (smard.de) German wind and solar generation forecasts as a new data source.`
- `Add OKTE (the Slovak market operator) intraday auction results as a new data source.`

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
   the reviewer. Their values were then compared with a second source of the provider:
   for Energy-Charts all 300 values of a 25-hour day were equal, for SMARD all 288
   values of one day and all 300 of the 25-hour day ([round 2][round2]).

What this does not show: it is two runs, one model, and two providers with open
licences. It says nothing about a provider with restrictive terms.

Repeat a run with `make proof-run NAME=<slug> PROMPT="<one line>"`
([`tools/proof-run.sh`](tools/proof-run.sh) says what the session can and cannot reach).

Every friction point found while adding sources is in the
[friction log](docs/friction-log.md): 53 entries, of which 36 were fixed and 14 were
left with the reason.

### Sources we did not build

- **JAO** (cross-border intraday capacity). The agent stopped at step 1: JAO's terms
  prohibit scraping and bots on all its systems, although an open API answers without a
  key. The owner dropped the source. The stop also showed where the rule was silent,
  and the rule was made explicit ([JAO record][jao]).
- **OKTE** (Slovak intraday auctions). No terms page was found, and the scope of its
  licence scheme is unclear. The owner's decision is open.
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

One run of a dataset does this
([`src/ingest/runner.py`](src/ingest/runner.py)):

1. Compute the window: now minus the manifest's `lookback`, to now plus its `lookahead`.
2. `fetch` through the platform's client (rate limit, retries). Each raw payload is
   written to object storage before anything is parsed. Raw is never modified.
3. `parse`, then validate: timezone-aware UTC, declared series only, values inside the
   manifest's bounds. One value outside its bounds fails the whole run.
4. Load in one transaction, under a lock per dataset: a row is inserted only if its
   value differs from the latest known value for that series and delivery time.
5. Record the run as `ok`, `empty` (nothing published yet) or `failed`.

Every run fetches its lookback again and inserts only what changed. So a run is safe to
repeat, and a later run fills what a failed run missed. A backfill is the same code
with a date range (`make backfill SOURCE=ote DATASET=dayahead_prices FROM=2026-11-02 TO=2026-11-08`).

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

A new source never needs a schema change. Values stay in the unit and currency the
provider reports.

`known_at` is the time the payload was fetched. A revised value is a new row with a
later `known_at`; the old row stays. So a backtest can ask what was known at a moment:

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
what is known now: the newest quarter-hours appear, and estimates that were empty have
values. To run it against the cluster (any database instance will do):

```sh
KC=$(terraform -chdir=deploy/terraform/cluster output -raw kubeconfig_path)
kubectl --kubeconfig "$KC" -n ingest exec -it ingest-db-1 -c postgres -- psql -U postgres -d ingest
```

<!-- 7b: add one real revised value from the cluster here (delivery period, value and known_at before and after), from the as-of evidence file of 2026-12-04 -->

The rule of `observation_as_of(ts)`
([`0003_as_of_earliest_gap_fill.sql`](db/migrations/0003_as_of_earliest_gap_fill.sql)):

- A row is visible when its publication time, or else its `known_at`, is at or before
  `ts`. No current source states a publication time, so `known_at` decides.
- Of the visible rows of one series and delivery time, the one fetched last wins.
- History loaded later by a backfill was not known at `ts`, so it is not returned. A
  second argument, `observation_as_of(ts, true)`, fills such gaps with the earliest
  known row. That mode is for research on history the system did not see. It is not
  safe for point-in-time use, and the SQL comment says so.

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
primary. Three rounds in a row, all passed ([chaos record][chaos]):
<!-- 7b: update this table and the paragraph below from the chaos evidence file of 2026-12-04 -->

| Round | New primary serving after | The interrupted run | Runs during the outage | Three healthy instances again, after the worker was started |
|---|---|---|---|---|
| 1 | 57 s | unfinished, 0 rows | 4, all ok or empty | 31 s |
| 2 | 51 s | unfinished, 0 rows | 3, all ok or empty | 34 s |
| 3 | 61 s | unfinished, 0 rows | 3, all ok or empty | 30 s |

What the script checked after each round: the interrupted run left no rows; afterwards
its window was complete (in round 3, 70080 of 70080 quarter-hours, each loaded once);
no unchanged value was stored twice; every period known before the stop was still
there; the rows written during the outage were unchanged after the old primary came
back. The checks are on runs of the example source. A job of a live source also ran
during the outage; its outcome is printed, not asserted, because it depends on the
provider. CI runs the same test on Linux for every shared change.

Alerts. There are two: a CronJob has not succeeded for three of its intervals (at
least 15 minutes), and a series has had no new value for longer than its manifest's
`freshness`. Both were shown firing and resolving in the cluster, with the thresholds
unchanged: a suspended CronJob fired the first alert 926 s after its last success, and
the second fired after its 10-minute wait ([alert record][alerts]).
<!-- 7b: add the result of the three-hour soak with all sources (the untouched /api/v1/alerts listing), from the alerts evidence file of 2026-12-04 -->

Footprint. The four node containers used 4.17 GiB together, with 7.748 GiB given to
Docker ([footprint record][footprint]). That was measured with the OTE datasets only.
<!-- 7b: update from the footprint evidence file of 2026-12-04 (all nine datasets) -->

## The data

Nine datasets from four providers ([deployment record][deploy], section 3). Units are
kept exactly as the provider reports them. "Schedule" is when a run starts, in the
provider's local time.

| Dataset | What it is | Why an intraday desk reads it | Unit, resolution | Published; schedule |
|---|---|---|---|---|
| `ote/dayahead_prices` | Czech day-ahead auction: price and total volume. | The reference price for the next day. | EUR/MWh, MWh; 15 min | Once a day, after the auction. Every 15 min. |
| `ote/ida_prices` | The three intraday auctions (IDA1, IDA2, IDA3): price and volume. | Each auction prices the same delivery periods again, later than the day-ahead auction. | EUR/MWh, MWh; 15 min | After each auction. Every 10 min. |
| `ote/intraday_continuous` | Continuous intraday market: price and traded volume per delivery period. | The market the desk trades in. | EUR/MWh, MWh; 15 min | While the market trades. Every 5 min. |
| `ote/imbalance_settlement` | System imbalance, its parts, settlement prices and costs. | The price an open position is settled at after delivery. | MWh, CZK/MWh, CZK; 15 min | After delivery, in versions; each run reads four days again. Every hour. |
| `ceps/system_imbalance` | Current imbalance of the Czech system. | Its size and direction drive the imbalance price. | MW; 1 min | A new minute about two minutes after it ends. Every 15 min. |
| `ceps/activated_balancing_power` | Average activated balancing power per product (aFRR and mFRR, up and down, and mFRR5). | Shows how the operator is correcting the imbalance right now. | MW; 1 min | As above. Every 15 min. |
| `ceps/imbalance_price_estimate` | ČEPS's estimate of the imbalance settlement price. | An early view of the settlement price, before OTE's settlement data. | Kč/MWh; 15 min | Up to about 15 min after the quarter-hour ends. Every 15 min. |
| `energy_charts/dayahead_prices` | Day-ahead prices of three zones next to the Czech one: DE-LU, AT, PL. | The spread to the Czech price shows where power is cheaper. | EUR/MWh; 15 min | Once a day; the auction result is out around 12:45 CET. Every hour at :15. |
| `smard/dayahead_generation_forecast` | Tomorrow's forecast of wind onshore, wind offshore and solar generation in DE-LU. | A large weather-driven supply next to the Czech zone; a change in it moves prices. | MWh per quarter-hour | Once a day, seen at 18:06. At 19:30 and 22:30. |

Where a publication time is given, it comes from a comment in the source's manifest
([`sources/<id>/source.yaml`](sources/)) that says how it was learned. OTE's manifest
states none. The manifests also hold the terms of each provider. OTE forbids reproducing its content
without consent, and ČEPS publishes no licence and is used by the owner's decision, so
neither may be redistributed. Energy-Charts and SMARD are CC BY 4.0.

## Known limits

### Harness

- The edit hook covers the edit tools inside the project directory only. A shell
  command can write any file. Seen in the proof runs: research files under `/tmp`, and
  one session that edited its own source through the shell. The `scope` check in CI is
  the gate.
- The edit hook allows paths that git ignores (not `.claude/`), so an agent can change
  `.venv/` or `.env` and falsify a local `make check`. CI is the gate.
- The maintainer override is an environment variable. A user-level
  `~/.claude/settings.json` can set it as well as the project's local file.
- The Stop hook blocks once per turn and skips committed work. A session can end with
  failing checks ([row 12](docs/evidence/rejected/12-stop-hook.txt)).
- The source lint is static. It can be evaded with deliberate effort: an SDK submodule
  imported through `from ingest.sdk import`, builtins reached by introspection or an
  alias, an allowed standard-library module that exposes `os` or `open`, a committed symbolic
  link, or patching SDK attributes at import. Review and the `scope` check remain.
- Source code runs with the database owner role and the object-store credentials in
  its environment. The lint and review are the only wall. Next step: separate database
  roles.
- The contract cannot tell a parser that ignores its payload and hard-codes the
  recorded days. A fixture's recorded day can be edited by hand. One clock-change day
  is required, so a spring-only fixture leaves autumn untested.
- The full-count check on a clock-change day covers only series that are complete on
  the normal day. A series that is short by definition, or by a bug, rests on the
  by-eye check of the `golden` summary.
- The determinism check parses under three hash seeds. A small set can come out in the
  same order under all three by chance. The timeout path of its child processes has no
  test, and an interrupted check can leave child processes running.
- A "nothing yet" answer with an empty body cannot be declared, neither as HTTP 204 nor
  as a declared 4xx. An agent stops and asks. It needs its own rule when a provider
  must have it (SMARD is close: see Data).
- `record` always fetches one whole local day. A `not-published` recording of a dataset
  split into time slots makes one request and one fixture per slot, and an answer to a
  request over several days cannot be recorded.
- The manifest's cron check accepts a range with a step wider than the range
  (`0-30/40`). Two of its functions split the fields by slightly different rules; no
  failing case is known.
- Small gaps in tests and in the proof-run launcher: three cases of the per-source
  secret check that the code handles have no test (own key, no secret, a disabled
  source); the launcher can leave a temporary directory behind and replaces
  inherited git configuration variables.
- The naming rule has no area code for a provider's aggregate that is neither a bidding
  zone nor one control area. Left until a second source needs it.
- No check sees a field of a response that `parse` drops without a comment. The rule
  "every field is used, checked or named as unused" is review only, as is the units rule.
- The example source generates no data after 2030.
- The advisory review runs locally (`make ai-review`), not in CI. Running it in CI
  needs an API key as a repository secret.
- A proof-run session runs as the user who starts it, with that user's files, network
  and credentials. Its deny rules are speed bumps, not a boundary. The owner chose to
  run without an operating-system sandbox. A `CLAUDE.md` in a directory above the
  worktree would still load, and a stopped session's child processes may keep running.
- The proof is small: two runs that built a source, one model, two providers with open
  licences.
- Left as they are, judged not to be gaps ([friction log](docs/friction-log.md)): a
  lint message when class attributes are copied from OTE; provider pages that render
  only with JavaScript; the agent harness blocking chains of `sleep`; `make ai-review`
  on an uncommitted change.
- OTE and the platform were built with the maintainer override on, so for OTE the
  proof of "only `sources/ote/` changed" is its commits
  ([deployment record][deploy], section 4), not the hook. ČEPS was built with the
  hook active.

### Data

- **OTE imbalance prices and costs.** Eight series have only a loose guard of ±1e9,
  because no bound is published. Validation is in effect off for them. Their names are
  OTE's own field names (`price_ware`, `price_re`, `price_waim`, `price_curve`).
- **OTE.** A response element the scraper does not know is dropped without a trace.
  The optional `Emerg` and `EmergencyState` fields are not parsed (no known unit).
- **OTE.** Its website shows only today and tomorrow, so the recorded day could not be
  compared there. Next-day values were compared after a run instead. One recorded day
  of `system_imbalance` differs slightly from a figure on OTE's site, probably a later
  version; this is not settled.
- **ČEPS.** An estimated price of exactly 0 is stored as null, because ČEPS documents
  no meaning for 0. The raw payloads keep the zeros, so a reparse can restore them.
- **ČEPS.** A minute timestamp is taken as the start of the minute (not documented).
  No sign convention is documented for the activation series, so their bounds are
  symmetric. ČEPS's interface document was not read. There is no spring clock-change
  fixture; a mismatch there fails loudly.
- **Energy-Charts.** A 200 answer with empty arrays makes `parse` return nothing, and a
  partial day is not detected. Only the advisory review caught this. SK is left out
  (its data is for private use only) and CZ is left out (OTE covers it).
- **SMARD.** Before next week's file exists, SMARD answers 404 with an empty body,
  which cannot be declared as "not published yet". The runs are scheduled after the
  usual publication time. A late publication on a Sunday fails two runs and alerts;
  the next good run fills the gap.
- **SMARD.** The endpoint is undocumented (SMARD's own pages call it). The unit comes
  from the headers of SMARD's CSV download, not from the JSON. The intraday update of
  the forecast is not included. The word `dayahead` in its names is the session's
  choice, not SMARD's word; names are permanent once loaded.
- **Units.** ČEPS's price is `Kč/MWh` and OTE's is `CZK/MWh`, each as the provider
  writes it. Energy-Charts answers `EUR / MWh`; the series is declared `EUR/MWh`, as
  its documentation writes it, and `parse` checks the response's spelling.
- **Not built:** ENTSO-E, JAO, OKTE; event-shaped data such as outages (it does not fit
  one value per period); a serving API; currency conversion.
- A key that disappears from a later response is not treated as withdrawn. The last
  known value stays the latest.
- A series' unit or resolution cannot change once loaded. A new variable is needed, or
  a manual database step. Resolutions above one hour are rejected by the manifest.
- An as-of query without a filter on series or time scans the whole table.
- `reparse` does not delete the rows of a payload that the old parser accepted and the
  fixed parser rejects. It also loads payloads of runs that died after storing raw,
  with their original `known_at`. It holds the whole range in memory and writes every
  row again, which is fine for days of data, not for months.
- The freshness targets of `ote/intraday_continuous` and `ote/imbalance_settlement` are
  not yet confirmed by a long idle run.
  <!-- 7b: update from the three-hour soak (alerts evidence file of 2026-12-04) -->

### Platform

- A Job's two retries run out before a database failover finishes. A scheduled run
  heals at its next schedule through the lookback. A manual backfill that a failover
  interrupts is run again by hand.
- No recorded run shows a missed schedule being filled by the lookback. That claim
  rests on tests of the rendered CronJob and of the runner.
- The chaos test asserts on runs of the example source only, and stops one node at a
  time.
- Each chaos round adds about 70,000 example rows to the local database
  ([chaos record][chaos]), so later rounds take longer.
- A backfill Job has the same deadline and memory limit as a scheduled run.
- The "CronJob not succeeding" threshold is a flat 26 hours for a schedule that is
  neither `*/N` nor hourly (SMARD's is one). A weekday-only schedule would alert at
  weekends.
- The staleness age is overstated when the newest thing learned was a revision of a
  delivery more than 31 days old: a false alert, never a missed one. The alert for
  "no freshness metrics at all" also fires when the exporter is up but every query
  fails.
- The rate limit is per pod. Datasets of one source that start in the same minute can
  together exceed the declared rate (four OTE datasets at :00).
- The client's User-Agent names the project but gives no contact address. A key in a
  request path or a POST body would not be redacted (no source has a key).
- Object store: the S3 identity has global admin rights. Write-once across two gateways
  that sync asynchronously is not linearizable. An endpoint that ignores the
  conditional put would overwrite silently; bucket versioning keeps the old bytes.
  After a node loss, new S3 connections can reach a dead gateway for a short time. The
  network policy limits ingress only, and the S3 port is open to every namespace
  (authentication guards it).
- Containers have memory limits only, except Grafana and its sidecar, which also have
  CPU limits after an overload ([record](docs/evidence/grafana-restart-2026-12-03.txt)).
- Monitoring is trimmed: no default rules (no Watchdog, no TargetDown), no admission
  webhook, Alertmanager has no receiver, one Prometheus. The exporter pod mounts the
  default service-account token. The run and row counters are table counts, so pruning
  `ingest_run` would look like a counter reset.
- `make up` does not revert a hand edit to a live object; the Helm provider sees no
  drift. An interrupted `make up` is recovered with `make down && make up`.
- The Terraform state files are readable by the local user's group and others, and
  hold cluster-admin credentials. They are local and git-ignored.
- On `make down` the `kind` provider also looks in `~/.kube/config` and removes a
  `kind-ingest` context if one is there.
- `make up TF=tofu` is untested.
- A run that died is closed as failed by age (15 minutes) at the next run of its
  dataset. A longer run outside the cluster would be closed early and corrected when
  it finishes.
- The demos left a failed run and its raw payloads in the local dev containers. No
  documented command removes them.
- Everything runs on one laptop: one `kind` cluster in Docker, with node-local volumes.

### CI

- `scope` always reports. It blocks a merge only if the repository makes it a required
  status check (this depends on the hosting plan) or a reviewer looks at it.
- A skipped job reads as passing. `e2e` is skipped on a pull request without the
  `shared-change` label, so a source is first deployed after its merge.
- `secrets` scans the history of the checked-out commit only. A secret on a branch with
  no pull request is seen when its pull request opens. Tags that the commit does not
  reach are not scanned.
- Row 9 (the made-up key) was red before that fix. Its pull request was closed and was
  not run again under the fixed job.
- The branch of row 9 stays on the remote on purpose. A scan of every branch reports
  its made-up key.
- gitleaks reads a `.gitleaks.toml` from the pull request's checkout, so a pull request
  could allow its own leak. `scope` reports that file as a shared change.
- `make check-deploy` downloads Kubernetes schemas from GitHub, so it needs network.

## Open decisions

These wait for the owner. Each has a safe default in place.

- **ČEPS zero price.** Stored as null. Whether 0 is a real price or "no estimate yet"
  is unconfirmed.
- **Currency spelling.** As the provider writes it (`Kč/MWh`) or the ISO code
  (`CZK/MWh`). The rule today is "exactly as the source reports it".
- **OTE imbalance field names and bounds.** Keep OTE's names or rename them, and which
  bounds to set. A series name is permanent once loaded.
- **The as-of rule.** Among visible rows the one fetched last wins, also when an
  earlier fetch carried a later publication time. And the gap-fill mode returns the
  earliest known row for history the system did not see. Both need the owner's
  confirmation.
- **OKTE.** Go ahead for internal use only, ask OKTE, or drop it.
- **SMARD lookback.** It is ten days. One file was seen rewritten nine days after its
  week ended; the advisory review suggests about sixteen days.
- **Energy-Charts empty arrays.** Whether a 200 answer with empty arrays should fail
  the run. Closing it is a source change of its own.

## Production gap

What a production deployment needs and this one does not have:

- **Backups.** None. No WAL archive and no base backups. The raw payloads in object
  storage allow a reparse, but they are not backed up either.
- **Secret store.** Secrets are Kubernetes Secrets that Terraform creates. An external
  secret store is not connected.
- **Ingress.** None. Grafana is reached by port-forward.
- **Alert receiver.** Alerts fire in Prometheus; Alertmanager routes them nowhere.
- **Database roles.** Jobs and migrations use the owner role. Only the exporter has its
  own read-only role.
- **Retention and compression.** None. The open-source edition of TimescaleDB is used
  for partitioning only.
- **OpenShift.** Not built and not tested. Everything was run on `kind` only.

## Decisions

One page each, under `docs/decisions/`: context, decision, what it costs, when to revisit.
<!-- 8b: link each line below to its file under docs/decisions/ -->

- CronJobs, and not Airflow or Kafka.
- One narrow bitemporal table, with `known_at` as the fetch time; the as-of function,
  its gap-fill and its tie rule.
- Insert-if-changed, and reparse.
- The split between `fetch` and `parse`, and the rule that a source imports only the SDK.
- The scope check on `pull_request_target`, with the hook as guidance.
- CloudNativePG with the open-source edition of TimescaleDB, and a quorum of one.
- SeaweedFS behind the plain S3 API, with write-once keys.
- Terraform in two stages, and a job list rendered at deploy.
- Failure classes, exit codes, and closing dead runs by age.
- Staleness alerts per job, and what freshness means.

The first design is [`docs/design/2026-11-30-intraday-ingest-design.md`](docs/design/2026-11-30-intraday-ingest-design.md).
It is out of date in places; where it differs, the code, the tests and the evidence
are right.

## How this was built

The code was written by AI agents. A controller session gave each task to an
implementer agent, and a separate reviewer agent read every task's change. Parts 1
and 2 each ended with a review of the whole branch.

The human owner made the decisions: which sources to build; to use ČEPS without a
published licence; to drop JAO; to leave OKTE open; every permission to merge; and
every change to the agent skill. Agents prepared each skill change as a patch, and
the owner applied it.

The three plans are in [`docs/plans/`](docs/plans/), and what was measured is in
[`docs/evidence/`](docs/evidence/). The proof-run sessions were separate from all of
this: they saw only the repository and one line of prompt.

[round1]: docs/evidence/proof-runs/round-1.md
[round2]: docs/evidence/proof-runs/round-2.md
[rejected]: docs/evidence/rejected/README.md
[jao]: docs/evidence/jao-stopped-at-terms-2026-12-03.md
[chaos]: docs/evidence/chaos-2026-12-03.txt
[deploy]: docs/evidence/sources-2026-12-04.txt
[alerts]: docs/evidence/alerts-2026-12-02.txt
[footprint]: docs/evidence/footprint-2026-12-02.txt
[canary]: docs/evidence/guard-fresh-worktree-2026-12-03.md
[pr8]: https://github.com/zuzukobaladze/intraday-market-data-ingest/pull/8
[pr9]: https://github.com/zuzukobaladze/intraday-market-data-ingest/pull/9
[pr10]: https://github.com/zuzukobaladze/intraday-market-data-ingest/pull/10
[pr11]: https://github.com/zuzukobaladze/intraday-market-data-ingest/pull/11
[pr12]: https://github.com/zuzukobaladze/intraday-market-data-ingest/pull/12
[pr13]: https://github.com/zuzukobaladze/intraday-market-data-ingest/pull/13
[pr14]: https://github.com/zuzukobaladze/intraday-market-data-ingest/pull/14
[pr15]: https://github.com/zuzukobaladze/intraday-market-data-ingest/pull/15
[pr16]: https://github.com/zuzukobaladze/intraday-market-data-ingest/pull/16
[pr18]: https://github.com/zuzukobaladze/intraday-market-data-ingest/pull/18
