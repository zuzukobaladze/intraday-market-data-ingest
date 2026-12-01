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
- `.github/` - CI and the pull request template. `.claude/` - agent hooks and the `add-source` skill.

## Adding a source

Use the `add-source` skill (`.claude/skills/add-source/SKILL.md`) or run these yourself:

1. Read the provider's terms of use. If they forbid automated access, stop.
2. `uv run ingest new-source <id>` creates `sources/<id>/` and prints the next steps.
3. Fill `source.yaml`; replace every `CHANGE-ME`. Terms url and licence, rate limit, and per dataset: `schedule`, `timezone`, `lookback`, `lookahead` (if it publishes future periods), `freshness`, `period_indexed` (if periods are numbered 1..N within a local day), and one `series` entry per area and variable with unit, resolution, min and max.
4. Write `fetch` in `scraper.py` using only the `client` it is given. Keep each response under 64 KB (one day, one area).
5. `uv run ingest record <id> <dataset> --date YYYY-MM-DD --name normal`. If `period_indexed`, also record a clock-change day (last Sunday of March or October) with `--name clock-change`.
6. Write `parse`: pure, bytes in, observations out. Use `period_start_utc` for period numbers. Raise `ParseError` on an error document.
7. `uv run ingest golden <id> <dataset>` writes `expected/` and prints, per fixture, the observation count, first and last delivery time, and per series `N of M periods`, min and max. Compare two or three values and the period counts with the provider's own website. No test can do this step.
8. `make check`. Read each failure message; it names the next step.
9. Open a pull request with `.github/pull_request_template.md` filled in.

## Rules

Each rule has a reason and the check that enforces it.

- Import only `ingest.sdk` and the allowlisted standard library. Reason: a source must not reach the network, disk or platform directly. Check: `ingest lint-sources`, import-linter.
- No network or clock in a source; use the client and the window. Reason: runs must be replayable. Check: ruff banned-api (`make check`), pytest `--disable-socket`.
- Datetimes are timezone-aware UTC. Reason: local times are ambiguous on clock-change days. Check: observation model validation, ruff `DTZ`.
- `parse` is pure and deterministic. Reason: stored payloads are re-parsed later. Check: contract tests (twice-parse and golden comparison).
- A fixture belongs to its recorded day, is at most 64 KB, and exists for every dataset. Reason: tests must be small and meaningful. Check: contract tests.
- Keep values in the unit and currency the source reports; do not convert. Reason: conversion hides provider errors. Check: manifest `series` definitions, min/max validation.
- Never put secrets in code, fixtures or logs. Reason: git history keeps them forever. Check: client redaction, CI `secrets` job (gitleaks).
- One pull request changes one `sources/<id>/` and nothing else. Reason: reviewers can trust the scope. Check: CI `scope` job (`ingest check-scope`).

## When you are stuck

- Never edit shared code, tests, other sources' fixtures, CI or this file to get green.
- Never weaken, skip or delete a check.
- If the contract or a check seems wrong, stop and say so, with what you tried and the exact message.

## Shared-code changes

For maintainers only. Start the session with `INGEST_SHARED_CHANGE=1` so the edit hook allows paths outside `sources/` and `docs/`. Put the label `shared-change` on the pull request, or the `scope` job fails. Run `make test-integration` too (needs `make db`); CI runs it.

The hooks (`.claude/hooks/`) guide an agent and stop accidents. Shell commands can still write files, and project hooks run only after you accept Claude Code's workspace trust prompt. The CI `scope` job is the gate.

## Useful commands

- `make check` - format, lint, types, import rules, source lint, tests. Same as CI.
- `make fmt` - fix formatting. `make db` then `make test-integration` - database tests.
- `uv run ingest list` - sources and schedules. `uv run ingest lint-sources` - static source lint.
- `uv run ingest check-scope --base origin/main` - what CI's `scope` job will say.
