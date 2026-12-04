# Agent and contributor guide

A platform that scrapes public intraday electricity-market data into one time-series
database. Each data source is one folder under `sources/`, and adding a source must
never require touching shared code.

## Map

- `sources/<id>/` - one source: `source.yaml` (manifest), `scraper.py` (`fetch`, `parse`), `fixtures/`, `expected/`. `sources/example/` is the reference; copy its shape.
- `src/ingest/` - shared platform code. `ingest.sdk` is the only part a source may import.
- `src/ingest/devtools/` - the commands you use to author a source, and the path-scope check.
- `tests/contract/` - tests generated for every source and dataset. You write no tests.
- `tests/core/`, `tests/sdk/` - tests of the platform itself.
- `db/migrations/` - database schema. `docs/` - design and plans.
- `deploy/` - the local Kubernetes deployment: image, Helm chart, Terraform (kind cluster, platform), smoke and chaos scripts.
- `.github/` - CI and the pull request template. `.claude/` - agent hooks and the `add-source` skill.

## Adding a source

Use the `add-source` skill (`.claude/skills/add-source/SKILL.md`) or run these yourself:

1. Find the provider's terms of use or licence. Stop and ask if they forbid automated access (general terms that ban bots or scraping do, even when an open API answers), or if you can find no terms or licence at all (then only the repository owner may decide; `terms.url` is the page where you looked, `terms.licence` says none was found and whose decision it was). A licence that permits reuse without mentioning automated access (for example CC BY 4.0) is fine; one that covers only part of the data (some areas): build only that part and say so in the pull request.
   Use the provider's documented interface; reading its documentation is research, also when it is a file (check what the link serves and its size first). An endpoint the provider's own public pages call may be used unless the terms forbid automated access or reverse engineering; the pull request says it is undocumented.
2. `uv run ingest new-source <id>` creates `sources/<id>/` and prints the next steps.
3. Fill `source.yaml`; replace every `CHANGE-ME`. Terms url and licence (`terms.redistribution` from the licence; false when in doubt), rate limit (none stated: a conservative one, said in a comment), and per dataset: `schedule`, `timezone`, `lookback`, `lookahead` (if it publishes future periods), `freshness`, `period_indexed` (required: true if periods are numbered 1..N within a local day), and one `series` entry per area and variable with unit, resolution, min and max. Units and fields are often clear only from a response: declare provisional `series`, record (step 5), then finish the manifest from what was recorded. Rules of thumb: `min`/`max` are market or physical limits (e.g. the harmonised clearing price limits), never the range `golden` prints, because one value outside them fails the whole run; a quantity with no upper limit (a price that is a cost divided by a volume), or with no known limit, gets a loose sanity guard chosen from what the quantity is, far beyond anything its definition makes plausible, with a comment saying why; `lookback` at least as long as the source keeps revising a value, and long enough to cover a missed run (revisions unknown: say so); `lookahead` as far ahead as the source publishes (zero for measurements, a day or two for auctions and forecasts); `freshness` per series: the longest normal gap between new values of any one series of the dataset (publication interval, the provider's delay and the schedule interval), plus a margin (a once-a-day auction needs more than a day), because it drives the staleness alert.
   Naming: `area` is the bidding-zone or control-area code as the market uses it (`CZ`, `DE-LU`, `AT`; not the provider's label), `FROM>TO` for a cross-border quantity (`CZ>DE-LU`); `variable` is a snake_case name of the quantity, specific enough to stand alone (`dayahead_price`, `system_imbalance`, `ida1_volume`), never including the area or unit; `unit` exactly as the source reports it (`EUR/MWh`, `CZK/MWh`, `MW`, `MWh`); one series per reported quantity; successive runs of a product that replace each other are separate series, revisions of one run the same series. Dataset and series ids say what the data is (power or energy) and are permanent once loaded.
   Values: a period the provider has not published yet is emitted as nothing; a value that cannot be a real reading (outside the market or physical limits, such as -999) and that the provider does not define is emitted as `None` with a comment; a value that could be real (such as 0) is stored as reported unless the provider defines it as "no value"; every value `parse` turns into `None` is listed under `## Decisions for the reviewer` with the provider's definition, or with the words "not defined by the provider" and why it cannot be a real reading; every field of a response is used, checked or named as unused in a comment.
4. Write `fetch` in `scraper.py` using only the `client` it is given. Keep each response under 64 KB (one day, one area); `record` fetches one whole local day, so split a larger day by local time range inside `fetch`. The contract runs `fetch` over one scheduled window: at least one request per local day (times the `normal`, `normal-2`, ... fixtures) if `period_indexed`; and all requests, at `rate_limit_per_minute`, before the next run (when `schedule` is `*/N` or one minute per hour) and within 10 minutes: the cluster stops a run, retries included, after the Job's 10 minutes.
5. `uv run ingest record <id> <dataset> --date YYYY-MM-DD --name normal`, and a future day with `--name not-published`, for every dataset. If a future day gets an error status with a fixed, non-empty body that means "nothing yet" (e.g. 404 `no content available`), declare it in `http.not_published_status`; if it gets neither that nor a successful empty answer, stop and ask. If `period_indexed`, or if `fetch` makes several requests per day (it writes `normal`, `normal-2`, `normal-3`, one per request), also record a clock-change day (last Sunday of March or October) with `--name clock-change`.
6. Write `parse`: pure, the recorded payload in, observations out. Use `period_start_utc` for period numbers. A "not published yet" response makes `parse` return nothing (the run is recorded as empty, which is normal). An error document makes it raise `ParseError` (the run fails); so must an empty body or an HTML error page (contract check).
7. `uv run ingest golden <id> <dataset>` writes `expected/` and prints, per fixture and per day (a day split over requests), the observation count, first and last delivery time, and per series `N of M periods`, nulls, min and max. Compare two or three values and the period counts with the provider's own website (a chart page may need a browser: compare with the page's own data requests): M is the full count for that day at the dataset's resolution (15-minute: 96, or 92/100 on clock-change days; hourly: 24, or 23/25; one-minute: 1,440, or 1,380/1,500). No test can do this step.
8. `make check`. Read each failure message; it names the next step.
9. `make run-dev SOURCE=<id> DATASET=<dataset>` twice (needs `make db s3`); the second run must log `rows_inserted=0`, unless the provider published new values in between. Paste both log lines into the pull request.
10. `uv run ingest check-scope --base origin/main` must say `source change` (`--base` takes any ref or commit; without `--head` it also counts uncommitted and untracked files); then open a pull request with `.github/pull_request_template.md` filled in; when you cannot push, give the filled template in your final message.

Once merged, a source is scheduled from its manifest at the next deployment (`make up`); no deployment change is needed.

## Rules

Each rule has a reason and the check that enforces it.

- Import only `ingest.sdk`, `defusedxml` (for XML, never `xml.etree`) and the standard-library allowlist in `src/ingest/devtools/source_lint.py`. Reason: a source must not reach the network, disk or platform directly. Check: `ingest lint-sources`, import-linter.
- No network or clock in a source; use the client and the window. Reason: runs must be replayable. Check: ruff banned-api (`make check`; `ingest lint-sources` rejects `noqa`, `type: ignore` and other suppression comments in a source), pytest `--disable-socket`.
- Datetimes are timezone-aware UTC. Reason: local times are ambiguous on clock-change days. Check: observation model validation, ruff `DTZ`.
- `parse` is pure and deterministic. Reason: stored payloads are re-parsed later. Check: contract tests (parse twice, and again in other processes; golden comparison).
- A fixture belongs to its recorded day, is at most 64 KB, and exists for every dataset. Reason: tests must be small and meaningful. Check: contract tests.
- Keep values in the unit and currency the source reports; do not convert. Reason: conversion hides provider errors. Check: review (pull request template); min/max validation catches gross scale errors only.
- Never put secrets in code, fixtures or logs; a key comes from the variable named in `http.auth.secret_env`, which must start with `INGEST_SECRET_<SOURCE_ID>_`; only that key reaches the source's pods. Reason: git history keeps them forever, and a source must never be handed a platform secret or another source's. Check: manifest validation, client redaction, CI `secrets` job (gitleaks).
- One pull request changes one `sources/<id>/` and nothing else. Reason: reviewers can trust the scope. Check: scope workflow in CI (`ingest check-scope`; it reports, see Shared-code changes).

## When you are stuck

- Never edit shared code, tests, other sources' fixtures, CI or this file to get green.
- Never weaken, skip or delete a check.
- If the contract or a check seems wrong, stop and say so, with what you tried and the exact message.
- Stop and ask when the data needs a login, key or payment.
- Stop and ask too when no unit is stated in the response, the provider's documentation or its own data downloads, or no clock-change day or "not published yet" answer can be recorded from it.
- A choice with a safe default (which series to leave out, a name) is not a reason to stop: take the conservative option and list it under `## Decisions for the reviewer` in the pull request.

## Shared-code changes

For maintainers only. Anything outside `sources/<id>/`, including `docs/` and this file, is a shared change. Put the label `shared-change` on the pull request, or the scope workflow fails. Run `make test-integration` too (needs `make db`); CI runs it.

The edit hook (`.claude/hooks/guard_paths.py`) blocks edits outside `sources/<id>/` unless the session has `INGEST_SHARED_CHANGE=1`, set by a maintainer in the git-ignored `.claude/settings.local.json` (the hook never lets an agent write under `.claude/`, also with the override; a change there goes to the human as a patch). The hooks guide an agent and stop accidents; shell commands can still write files, and project hooks run only after you accept Claude Code's workspace trust prompt.

The gate is `.github/workflows/scope.yml`, run from the base branch so a pull request cannot edit its own judge. It always reports; it blocks a merge only if the repository marks it a required status check (depends on the hosting plan) or a reviewer looks at it.

## Useful commands

- `make check` - format, lint, types, import rules, source lint, tests. Same as CI.
- `make fmt` - fix formatting. `make db` then `make test-integration` - database tests.
- `uv run ingest list` - sources and schedules. `uv run ingest lint-sources` - static source lint.
- `uv run ingest check-scope --base origin/main` - what the scope workflow will say (any ref or commit as base).
- `docs/review-rubric.md` - what a reviewer asks of a source change; `make ai-review BASE=origin/main` - an advisory model review against it.
- `make up` - the whole system on a local kind cluster, then a smoke test (needs Docker with 7 GiB).
- `make chaos` - stops the worker hosting the database primary during a load and checks nothing is lost (several minutes; after `make up`).
- `make check-deploy` - chart lint and schema check, Terraform validate, deployment tests; no cluster needed. CI runs it.
- Commands quoted in tool messages omit the `uv run` prefix; add it.
