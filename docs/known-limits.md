# Known limits

The complete list, in four groups: harness, data, platform, CI. The [README](../README.md)
names the ones a reviewer most needs. The open decisions, each with a recommendation,
and the production gap are in the README.

## Harness

- The edit hook covers the edit tools inside the project directory only. A shell
  command can write any file. Seen in the proof runs: research files under `/tmp`, and
  one session that edited its own source through the shell. The `scope` check in CI is
  the gate.
- The edit hook blocks an agent's edits under `.claude/` also with the maintainer
  override on, but it covers the edit tools only: a shell command can still write under
  `.claude/`, the hooks and the override's settings file included.
- The edit hook allows paths that git ignores (not `.claude/`), so an agent can change
  `.venv/` or `.env` and falsify a local `make check`. CI is the gate.
- The maintainer override is an environment variable. A user-level
  `~/.claude/settings.json` can set it as well as the project's local file.
- The Stop hook blocks once per turn and skips committed work. A session can end with
  failing checks ([row 12](evidence/rejected/12-stop-hook.txt)).
- The source lint is static. It can be evaded with deliberate effort: an SDK submodule
  imported through `from ingest.sdk import`, `import ingest.sdk` followed by a use of
  `ingest.db`, builtins reached by introspection or an alias, an allowed
  standard-library module that exposes `os` or `open`, a committed symbolic link, or
  patching SDK attributes at import. Review and the `scope` check remain.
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
- The contract tries only two non-payload shapes on `parse`, an empty body and an HTML
  page. A provider's own error document, or a valid but empty document, that `parse`
  reads as "nothing yet" is seen only by review (rubric question 8). Energy-Charts'
  empty lists were such a case.
- In a linked git worktree the main checkout's `.claude/settings.local.json` is outside
  the session's project directory, so the edit tools can write it (the hook fails open
  there), and the CLI reads the maintainer override from it. The proof-run launcher
  keeps it out ([`tools/proof-run.sh`](../tools/proof-run.sh), header); an ordinary
  session in a worktree does not.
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
  licences. Those two re-tested the cases the road had been repaired for; the one
  held-out run (PSE) stopped correctly at the terms rule and built nothing.
- Left as they are, judged not to be gaps ([friction log](friction-log.md)): a
  lint message when class attributes are copied from OTE; provider pages that render
  only with JavaScript; the agent harness blocking chains of `sleep`; `make ai-review`
  on an uncommitted change.
- OTE and the platform were built with the maintainer override on, so for OTE the
  proof of "only `sources/ote/` changed" is its commits
  ([deployment record](evidence/sources-2026-12-04.txt), section 4), not the hook.
  ČEPS was built with the hook active.

## Data

- **Loose guards of ±1e9.** Eight OTE imbalance price and cost series, and
  `ceps/imbalance_price_estimate`, have only a sanity guard of ±1e9, because no bound
  is published and such a price has no upper limit. Validation is in effect off for
  them. The names of the OTE series are OTE's own field names (`price_ware`,
  `price_re`, `price_waim`, `price_curve`).
- **OTE.** `imbalance_settlement` always asks for version 0. What version 0 is, and
  whether later versions change the values, is not established
  ([advisory review of OTE](evidence/ai-review-ote-2026-12-03.md), question 5). A
  correction made later than the four-day lookback would not be picked up.
- **OTE.** A response element the scraper does not know is dropped without a trace.
  The optional `Emerg` and `EmergencyState` fields are not parsed (no known unit).
- **OTE.** Its website shows only today and tomorrow, so the recorded day could not be
  compared there. Next-day values were compared after a run instead. One recorded day
  of `system_imbalance` differs slightly from a figure on OTE's site, probably a later
  version; this is not settled.
- **OTE.** All six clock-change fixtures are for 2026-10-25 (autumn). No spring
  (23-hour) day is recorded for OTE; the 92-period day rests on the time helper's tests.
- **ČEPS.** A 0 in `imbalance_price_estimate` is stored as reported, but it may mean
  "no estimate": ČEPS does not say. The estimate for the latest quarter-hour is first 0
  and is replaced by a price minutes later (stored as a revision), and many
  long-system quarter-hours stay 0 days later. In the golden files
  (`sources/ceps/expected/`, the three datasets joined by quarter-hour, a quarter-hour
  counted as long when the mean of its minute imbalances is above zero) 35 of 96
  quarter-hours are 0 on 2026-12-01, all of them long (the other 15 long and all 46
  short quarter-hours have a price), and 25 of 100 on 2026-10-25, 21 long and 4 short.
  An average over such a period mixes zeros of unknown meaning with prices.
- **ČEPS.** A minute timestamp is taken as the start of the minute (not documented).
  No sign convention is documented for the activation series, so their bounds are
  symmetric. ČEPS's interface description was read on 2026-12-04: it names the price
  estimate data set but does not define the estimate, its unit or the meaning of 0, so
  the definition in `sources/ceps/source.yaml` is inferred. There is no spring
  clock-change fixture; a mismatch there fails loudly.
- **Energy-Charts.** A partial day is not detected. SK is left out (its data is for
  private use only) and CZ is left out (OTE covers it). (A 200 answer with empty lists
  was read as a day without data; after the final review a source-only pull request
  made it fail the run.)
- **Energy-Charts.** `parse` accepts only a 15-minute grid, so a backfill of days
  before 2025-10-01 (hourly products) fails by design, and one irregular step in one
  zone fails the run for all three zones.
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
- **Not built:** ENTSO-E, JAO, OKTE, PSE; event-shaped data such as outages (it does
  not fit one value per period); a serving API; currency conversion.
- A key that disappears from a later response is not treated as withdrawn. The last
  known value stays the latest.
- A series' unit or resolution cannot change once loaded. A new variable is needed, or
  a manual database step. Resolutions above one hour are rejected by the manifest.
- An as-of query without a filter on series or time scans the whole table.
- `reparse` does not delete the rows of a payload that the old parser accepted and the
  fixed parser rejects. It also loads payloads of runs that died after storing raw,
  with their original `known_at`. It holds the whole range in memory and writes every
  row again, which is fine for days of data, not for months.
- 28 of the 34 freshness targets of the scheduled series were exercised by one untouched
  window of three hours, on 5 December, with no alert
  ([soak record](evidence/soak-2026-12-05.txt)). `ote/intraday_continuous` used at most
  33% of its target. `ote/imbalance_settlement` used 48% over a gap that began at the
  first load after deployment, 23 h earlier; a full day would be about 50%. The six `ote/ida_prices` series learned no
  new value in the window, and SMARD has not run, so their targets are untested. One
  window says nothing about other days. (The first attempt, on 4 December, was cut
  short; [record](evidence/alerts-soak-2026-12-05.txt).)

## Platform

- A Job's two retries run out before a database failover finishes. A scheduled run
  heals at its next schedule through the lookback. A manual backfill that a failover
  interrupts is run again by hand.
- The lookback fills missed schedules only as far back as it reaches. This was shown
  once, after the laptop slept for 15.5 hours. The first run after the wake loaded every
  missed period of `ote/intraday_continuous` and `ceps/imbalance_price_estimate`. The two
  ČEPS datasets with a two-hour lookback kept a gap of 13.5 hours
  ([soak record](evidence/alerts-soak-2026-12-05.txt), section 4) until `make backfill`
  filled it the next morning ([backfill record](evidence/backfill-2026-12-05.txt)).
- A laptop that sleeps runs no CronJob, and a schedule missed by more than 5 minutes is
  skipped, not run late. After the wake the probes timed out and the kubelet restarted
  the primary's database container once, without a failover (same record, section 6).
- The chaos test asserts on runs of the example source only, and stops one node at a
  time.
- Each chaos round adds about 70,000 example rows to the local database
  ([chaos record](evidence/chaos-2026-12-03.txt)), so later rounds take longer.
- A backfill Job has the same deadline and memory limit as a scheduled run.
- A Job, retries included, is stopped after 10 minutes. The contract checks that one
  run's requests fit in that time at the declared rate, but not the retries:
  Energy-Charts needs 270 s of the 600, so a run that fails late leaves no time for a
  retry, and a backfill of more than about six days of it cannot finish in one Job.
- The "CronJob not succeeding" threshold is a flat 26 hours for a schedule that is
  neither `*/N` nor hourly (SMARD's is one). A weekday-only schedule would alert at
  weekends.
- The staleness age is overstated when the newest thing learned was a revision of a
  delivery more than 31 days old: a false alert, never a missed one. The alert for
  "no freshness metrics at all" also fires when the exporter is up but every query
  fails.
- The rate limit is per pod. Datasets of one source that start in the same minute can
  together exceed the declared rate (four OTE datasets at :00).
- An HTTP 4xx status that the manifest does not declare as "not published" raises
  `FetchError`, which counts as retryable: the run exits 1 and the Job retries it twice,
  although the answer will not change.
- Raw keys contain the database's run id. If the database is rebuilt while the bucket is
  kept (reparse supports this), run ids start again, and a key already used on the same
  day makes the write fail. Nothing is overwritten; the run fails.
- The client's User-Agent names the project but gives no contact address. A key in a
  request path or a POST body would not be redacted (no source has a key).
- Object store: the S3 identity has global admin rights. Write-once across two gateways
  that sync asynchronously is not linearizable. An endpoint that ignores the
  conditional put would overwrite silently; bucket versioning keeps the old bytes.
  After a node loss, new S3 connections can reach a dead gateway for a short time. The
  network policy limits ingress only, and the S3 port is open to every namespace
  (authentication guards it).
- Containers have memory limits only, except Grafana and its sidecar, which also have
  CPU limits after an overload ([record](evidence/grafana-restart-2026-12-03.txt)).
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

## CI

- `scope` always reports. It blocks a merge only if the repository makes it a required
  status check (this depends on the hosting plan) or a reviewer looks at it.
- The `shared-change` label alone turns `scope` green, and nothing checks who added it.
  Anyone with triage or write access can add it, and so can an agent with a `gh` login
  (only proof runs deny `gh`). "For maintainers only" is prose in `AGENTS.md`.
- The `shared-change` label is a standing approval: later pushes to a labelled pull
  request run `e2e` without a new review (comment in `.github/workflows/deploy.yml`).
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
