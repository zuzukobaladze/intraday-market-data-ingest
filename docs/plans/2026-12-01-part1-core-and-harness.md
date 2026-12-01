# Part 1: Core, Harness and First Source — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A repository where `make check` enforces the source contract, and one real source (OTE) runs end to end on a laptop, added using only the paved road.

**Architecture:** A Python package `ingest` holds shared code; `ingest.sdk` is the only part a source may import. Each source is a folder under `sources/` with a manifest and a scraper exposing `fetch` (network through a supplied client) and `parse` (pure). A runner fetches, stores raw payloads, validates, and loads append-only rows keyed by delivery time and fetch time.

**Tech Stack:** Python 3.13, uv, pydantic 2, httpx, defusedxml, psycopg 3, PyYAML, argparse; pytest, pytest-socket, hypothesis, ruff, mypy (strict), import-linter; PostgreSQL 18 with TimescaleDB open-source edition (`timescale/timescaledb:2.31.2-pg18-oss` for development and CI); GitHub Actions.

**Spec:** `docs/design/2026-11-30-intraday-ingest-design.md`

**This is part 1 of 3.** Part 2 (cluster, deployment, monitoring, chaos test) and part 3 (ČEPS, ENTSO-E or JAO, advisory AI review, proof runs, rejected pull requests, README, decision records) get their own plans once this one is done, because they depend on what it teaches.

## Global Constraints

- Sources import only `ingest.sdk` and the standard library plus `defusedxml`. No `httpx`, `requests`, `urllib`, `socket`, `boto3`, `psycopg`, `subprocess`, `datetime.now`, `time.time` in `sources/`.
- Every datetime is timezone-aware. Stored delivery times are UTC.
- `parse` is pure: no network, clock, files or environment.
- Adding a source touches only `sources/<id>/`.
- No SOAP framework: request templates and an XML parser.
- Values are stored in the unit and currency reported. No conversion.
- `known_at` is the fetch time of the raw payload, never the load time.
- Raw payloads are never modified after writing.
- Tests never touch the network (`--disable-socket` by default). Database tests carry the `integration` marker and need `DATABASE_URL`.
- Fixtures: at most 64 KB each, at most one delivery day each, secrets redacted.
- `make check` runs the same commands locally and in CI.
- Tasks 2 and 3 are **implemented by the candidate by hand**. The agent writes the failing tests, then reviews. The agent does not write those implementations.

## Review Focus

1. **HTTP 200 carrying an error** (SOAP fault, HTML error page): the run is `failed`, not `empty`. → Task 8.
2. **Clock-change days**: 92 and 100 periods map to correct UTC instants; index 97 on a normal day raises. → Task 2.
3. **Value changes A → B → A**: the third value is inserted, because comparison is against the latest row, not any earlier row. → Task 7.
4. **Same payload loaded twice** (retry, overlapping run): no duplicate rows, no error. → Task 7.
5. **One bad payload among several in a run**: nothing from that run is loaded, all raw payloads are kept, outcome is `failed`. → Task 8.

## File Structure

```
pyproject.toml  Makefile  .python-version  .gitignore
AGENTS.md  CLAUDE.md
src/ingest/
  sdk/__init__.py     public surface for sources (re-exports)
  sdk/timeutil.py     period index <-> UTC                      (candidate)
  sdk/model.py        Observation, RawPayload, Window           (candidate)
  sdk/source.py       Dataset protocol                          (candidate)
  sdk/http.py         SourceClient
  manifest.py         manifest model and loader
  registry.py         discover and import sources
  rawstore.py         RawStore protocol, FsRawStore
  db.py               migrate, load_observations, run records
  validate.py         dataset-level checks
  runner.py           one run, start to finish
  devtools/scope.py   classify changed paths
  devtools/scaffold.py, devtools/record.py
  devtools/template/  files copied by new-source
  cli.py              argparse entry point `ingest`
db/migrations/0001_init.sql
sources/__init__.py
sources/example/      fake source that exercises the contract suite
sources/ote/
tests/sdk/  tests/core/  tests/contract/test_sources.py  tests/conftest.py
.github/workflows/ci.yml  .github/pull_request_template.md
.claude/settings.json  .claude/skills/add-source/SKILL.md
```

---

### Task 1: Skeleton and check pipeline

**Files:** Create `pyproject.toml`, `Makefile`, `.python-version` (`3.13`), `.gitignore`, `src/ingest/__init__.py`, `sources/__init__.py`, `tests/conftest.py`, `tests/core/test_smoke.py`.

**Produces:** `make check` = `ruff format --check`, `ruff check`, `mypy`, `lint-imports`, `pytest -m "not integration"`. `make test-integration` = `pytest -m integration`. `make db` starts the development database container on port 5432.

- [ ] **Step 1:** `git init`; create `pyproject.toml` with the stack above, console script `ingest = "ingest.cli:main"`, and:
  - ruff: `select = ["E","F","I","B","UP","DTZ","TID","SIM","RUF"]`; `flake8-tidy-imports.banned-api` for every module and call listed in Global Constraints; `per-file-ignores = {"src/ingest/**" = ["TID251"], "tests/**" = ["TID251"]}`.
  - mypy: `strict = true`, pydantic plugin, `files = ["src", "sources", "tests"]`.
  - pytest: `addopts = "--disable-socket --strict-markers"`, marker `integration`.
  - import-linter: one `forbidden` contract, source `sources`, forbidden every `ingest.*` module except `ingest.sdk`; one `forbidden` contract, source `ingest`, forbidden `sources`, with `ingest.registry` ignored.
- [ ] **Step 2:** Write `tests/core/test_smoke.py::test_package_imports` asserting `import ingest` works.
- [ ] **Step 3:** Run `make check`. Expected: all five commands pass.
- [ ] **Step 4:** Prove the ban works: temporarily add `import httpx` to `sources/__init__.py`, run `make check`, expect a `TID251` failure, then remove it.
- [ ] **Step 5:** Commit: `chore: project skeleton and check pipeline`.

### Task 2: Time helper (candidate implements)

**Files:** Create `src/ingest/sdk/timeutil.py`; Test `tests/sdk/test_timeutil.py`.

**Produces:**
- `periods_in_day(day: date, tz: str, resolution: timedelta = timedelta(minutes=15)) -> int`
- `period_start_utc(day: date, index: int, tz: str, resolution: timedelta = timedelta(minutes=15)) -> datetime` — `index` is 1-based; returns an aware UTC datetime; raises `ValueError` when `index` is outside `1..periods_in_day`.

- [ ] **Step 1 (agent):** Write failing tests:

```python
PRG = "Europe/Prague"
def test_normal_day_has_96():            assert periods_in_day(date(2026, 11, 29), PRG) == 96
def test_autumn_change_has_100():        assert periods_in_day(date(2026, 10, 25), PRG) == 100
def test_spring_change_has_92():         assert periods_in_day(date(2026, 3, 29), PRG) == 92
def test_hourly_resolution():            assert periods_in_day(date(2026, 10, 25), PRG, timedelta(hours=1)) == 25
def test_first_period_winter():
    assert period_start_utc(date(2026, 11, 29), 1, PRG) == datetime(2026, 11, 28, 23, 0, tzinfo=UTC)
def test_first_period_summer():
    assert period_start_utc(date(2026, 7, 1), 1, PRG) == datetime(2026, 6, 30, 22, 0, tzinfo=UTC)
def test_autumn_repeated_hour_is_distinct():
    a = period_start_utc(date(2026, 10, 25), 9, PRG)    # 02:00 CEST
    b = period_start_utc(date(2026, 10, 25), 13, PRG)   # 02:00 CET
    assert b - a == timedelta(hours=1)
def test_spring_skips_missing_hour():
    assert period_start_utc(date(2026, 3, 29), 9, PRG) == datetime(2026, 3, 29, 1, 0, tzinfo=UTC)
def test_index_out_of_range():
    with pytest.raises(ValueError): period_start_utc(date(2026, 11, 29), 97, PRG)
    with pytest.raises(ValueError): period_start_utc(date(2026, 11, 29), 0, PRG)
@given(st.dates(date(2020, 1, 1), date(2035, 12, 31)))
def test_periods_are_contiguous_and_cover_the_day(day):
    n = periods_in_day(day, PRG)
    starts = [period_start_utc(day, i, PRG) for i in range(1, n + 1)]
    assert all(b - a == timedelta(minutes=15) for a, b in zip(starts, starts[1:]))
    assert starts[-1] + timedelta(minutes=15) == period_start_utc(day + timedelta(days=1), 1, PRG)
```

- [ ] **Step 2:** Run `pytest tests/sdk/test_timeutil.py`. Expected: fails on import.
- [ ] **Step 3 (candidate):** Implement both functions. Approach: convert local midnight of `day` and of the next day to UTC with `zoneinfo`, and do all arithmetic in UTC.
- [ ] **Step 4:** Run the tests. Expected: pass. Agent reviews the implementation.
- [ ] **Step 5:** Commit: `feat(sdk): period index to UTC conversion`.

### Task 3: Model and source protocol (candidate implements)

**Files:** Create `src/ingest/sdk/model.py`, `src/ingest/sdk/source.py`, `src/ingest/sdk/__init__.py`; Test `tests/sdk/test_model.py`.

**Produces** (all frozen pydantic models, re-exported from `ingest.sdk` together with the Task 2 functions):
- `Observation(area: str, variable: str, delivery_start: datetime, value: float | None, source_published_at: datetime | None = None)` — both datetimes must be aware and are normalised to UTC; naive raises `ValidationError`; `value` rejects NaN and infinity.
- `RawPayload(content: bytes, media_type: str, url: str, status: int, fetched_at: datetime, meta: dict[str, str] = {})`
- `Window(start: datetime, end: datetime)` — aware, `start < end`, half-open; method `local_days(tz: str) -> list[date]` returns every local calendar day the window touches.
- `class Dataset(Protocol)`: `fetch(self, window: Window, client: SourceClient) -> Iterable[RawPayload]` and `parse(self, raw: RawPayload) -> Iterable[Observation]`.
- A source's `scraper.py` exposes `DATASETS: dict[str, Dataset]`, keyed by the dataset ids in its manifest.

- [ ] **Step 1 (agent):** Write failing tests: naive `delivery_start` raises; `+01:00` input equals the same instant in UTC and `.tzinfo` is UTC; `value=float("nan")` raises; `value=None` accepted; `Observation` is hashable and immutable; `Window(start, start)` raises; `Window(2026-10-24T22:00Z, 2026-10-25T23:00Z).local_days("Europe/Prague") == [date(2026,10,25)]`; a window ending exactly at local midnight does not include the next day.
- [ ] **Step 2:** Run. Expected: fails on import.
- [ ] **Step 3 (candidate):** Implement. `SourceClient` is imported under `TYPE_CHECKING` only, since Task 5 creates it.
- [ ] **Step 4:** Run tests and `make check`. Expected: pass. Agent reviews.
- [ ] **Step 5:** Commit: `feat(sdk): observation model and dataset protocol`.

### Task 4: Manifest and registry

**Files:** Create `src/ingest/manifest.py`, `src/ingest/registry.py`; Test `tests/core/test_manifest.py`, `tests/core/test_registry.py`.

**Produces:**
- `HttpSpec` (pydantic): `base_url`, `rate_limit_per_minute: int`, `auth: {kind: "query"|"header", name, secret_env} | None`, `secret_params: list[str] = []`. It is defined in `src/ingest/sdk/http.py` (created in this task, extended in Task 5) so that `ingest.sdk` never imports the rest of `ingest`.
- `Manifest` (pydantic, `extra="forbid"`): `id` (must equal folder name, `^[a-z][a-z0-9_]*$`), `owner`, `description`, `enabled: bool = True`, `terms{url, licence, redistribution: bool}`, `http: HttpSpec`, `datasets: dict[str, DatasetSpec]`.
- `DatasetSpec`: `schedule` (5-field cron), `timezone` (valid IANA name), `lookback: timedelta`, `freshness: timedelta`, `period_indexed: bool = False`, `series: list[SeriesSpec]` (non-empty, unique `(area, variable)`).
- `SeriesSpec`: `area`, `variable`, `unit`, `resolution: timedelta`, `min: float`, `max: float` (`min < max`).
- `load_manifest(path: Path) -> Manifest`
- `LoadedSource(manifest: Manifest, datasets: dict[str, Dataset], path: Path)`
- `discover(root: Path = Path("sources")) -> dict[str, LoadedSource]` — imports `sources.<id>.scraper`; raises `RegistryError` if `DATASETS` keys differ from the manifest's dataset ids.

- [ ] **Step 1:** Write failing tests, one per rule above: missing `terms`, missing `owner`, unknown top-level key, bad cron, bad time zone, duplicate series, `min >= max`, id not matching folder, `DATASETS` key mismatch; and one valid manifest that loads.
- [ ] **Step 2:** Run. Expected: fail.
- [ ] **Step 3:** Implement. ISO-8601 durations (`PT15M`, `P2D`) parse through pydantic's `timedelta`.
- [ ] **Step 4:** Run tests and `make check`. Expected: pass.
- [ ] **Step 5:** Commit: `feat: source manifest and registry`.

### Task 5: HTTP client

**Files:** Create `src/ingest/sdk/http.py`; Test `tests/core/test_http.py` (uses `httpx.MockTransport`, injected `sleep` and `now`).

**Produces:** `SourceClient(http: HttpSpec, *, transport=None, sleep=time.sleep, now=<utc now>, environ=os.environ)` with
- `get(path: str, *, params: Mapping[str, str] | None = None, headers: Mapping[str, str] | None = None, meta: Mapping[str, str] | None = None) -> RawPayload`
- `post(path: str, *, content: bytes, headers: Mapping[str, str] | None = None, meta: Mapping[str, str] | None = None) -> RawPayload`
- `class FetchError(Exception)`

Behaviour: timeout 30 s; `User-Agent: intraday-ingest/<version>`; at most 4 attempts on transport errors, 429 and 5xx, waiting 1, 2, 4 s or `Retry-After` if larger; any other 4xx or exhausted retries raise `FetchError`; spacing between requests of at least `60 / rate_limit_per_minute` seconds; auth value read from `environ[secret_env]` and added as a query parameter or header; `RawPayload.url` has the auth value and every `secret_params` value replaced by `REDACTED`.

- [ ] **Step 1:** Write failing tests: retries then succeeds on 503, 503, 200 with sleeps `[1, 2]`; honours `Retry-After: 7`; 404 raises without retry; four 500s raise `FetchError`; two calls with limit 30/min sleep 2 s between them; token is sent but `payload.url` contains `REDACTED` and not the token; `meta` is carried into the payload.
- [ ] **Step 2–4:** Run (fail), implement, run tests and `make check` (pass).
- [ ] **Step 5:** Commit: `feat(sdk): rate-limited retrying HTTP client`.

### Task 6: Raw store

**Files:** Create `src/ingest/rawstore.py`; Test `tests/core/test_rawstore.py`.

**Produces:**
- `class RawStore(Protocol)`: `put(source: str, dataset: str, run_id: int, seq: int, payload: RawPayload) -> str` (returns the reference) and `list(source: str, dataset: str, fetched_from: datetime, fetched_to: datetime) -> Iterator[tuple[str, RawPayload]]`.
- `FsRawStore(root: Path)`. Key: `{source}/{dataset}/{fetched_at:%Y/%m/%d}/{run_id}-{seq}.raw` plus `.meta.json` beside it (all `RawPayload` fields except `content`, and a `sha256`).

The S3 implementation belongs to part 2.

- [ ] **Step 1:** Write failing tests: put then list returns an equal payload; `put` to an existing key raises `FileExistsError`; `list` filters by fetch time and returns in fetch order; binary content round-trips byte for byte.
- [ ] **Step 2–4:** Run (fail), implement, run (pass).
- [ ] **Step 5:** Commit: `feat: filesystem raw store`.

### Task 7: Database

**Files:** Create `db/migrations/0001_init.sql`, `src/ingest/db.py`; Test `tests/core/test_db.py` (`integration`).

**Produces:**
- Schema exactly as design section 7.3: `series` (unique `source, dataset, area, variable`), `ingest_run` (`kind` in `scheduled|backfill|reparse`, `outcome` in `ok|empty|failed`, window, timestamps, `rows_parsed`, `rows_inserted`, `error`), `observation` as a hypertable on `delivery_start` with primary key `(series_id, delivery_start, known_at)`, view `observation_latest`, function `observation_as_of(ts timestamptz, include_backfilled boolean default false)`.
- `migrate(conn) -> list[str]` — applies unapplied files from `db/migrations` in name order, each in a transaction, recorded in `schema_migration`.
- `sync_series(conn, manifest: Manifest) -> dict[tuple[str, str, str], int]` — upserts series, returns `(dataset, area, variable) -> id`.
- `start_run(conn, source, dataset, kind, window) -> int`; `finish_run(conn, run_id, outcome, rows_parsed, rows_inserted, error=None) -> None`.
- `Row = (series_id: int, delivery_start, known_at, value, source_published_at, raw_ref: str)`
- `load_observations(conn, rows: Sequence[Row], *, run_id: int, backfilled: bool, reparse: bool = False) -> int` — returns rows written. Normal mode inserts a row only when `value IS DISTINCT FROM` the latest stored value for that series and delivery time, and ignores primary-key conflicts. Reparse mode upserts on the primary key.

- [ ] **Step 1:** Write failing tests against a migrated empty database:
  - migrating twice applies nothing the second time;
  - same value at a later `known_at` writes 0 rows;
  - values 1.0, 2.0, 1.0 at three `known_at` write 3 rows, and `observation_latest` shows 1.0;
  - the identical batch loaded twice writes 0 the second time and does not raise;
  - `None` after 1.0 is written, then `None` again is not;
  - `observation_as_of(t)` returns the value known at `t`, uses `source_published_at` when present, and hides `backfilled` rows unless asked;
  - reparse overwrites the value at the same key.
- [ ] **Step 2:** `make db`, run `make test-integration`. Expected: fail.
- [ ] **Step 3:** Write the migration and implement `db.py`. Load through a temporary staging table and one `INSERT … SELECT`.
- [ ] **Step 4:** Run `make test-integration` and `make check`. Expected: pass.
- [ ] **Step 5:** Commit: `feat: schema, migrations and append-only loading`.

### Task 8: Validation, runner and CLI

**Files:** Create `src/ingest/validate.py`, `src/ingest/runner.py`, `src/ingest/cli.py`; Test `tests/core/test_validate.py`, `tests/core/test_runner.py` (`integration`, with an in-test fake dataset).

**Produces:**
- `validate(observations: Iterable[Observation], spec: DatasetSpec) -> list[Observation]`; raises `ValidationFailed(reasons: list[str])` for: `(area, variable)` not declared, value outside `[min, max]`, duplicate `(area, variable, delivery_start)`, `delivery_start` not aligned to the series resolution.
- `RunResult(outcome: Literal["ok","empty","failed"], rows_parsed: int, rows_inserted: int, error: str | None)`
- `run_dataset(source: LoadedSource, dataset_id: str, window: Window, *, client: SourceClient, raw: RawStore, conn, kind: Literal["scheduled","backfill"]) -> RunResult`
- `reparse_dataset(source, dataset_id, fetched_from, fetched_to, *, raw, conn) -> RunResult`
- CLI: `ingest migrate`; `ingest run <source> <dataset>` (window = now minus `lookback` to now); `ingest backfill <source> <dataset> --from DATE --to DATE`; `ingest reparse <source> <dataset> --from DATE --to DATE`; `ingest list`. Settings from `DATABASE_URL` and `INGEST_RAW_DIR`. Exit code 0 for `ok` and `empty`, 1 for `failed`.

Run order: start run → fetch all → put every payload → parse and validate all → one transaction: load, finish run. Zero observations gives `empty`. Any exception after fetching gives `failed` with raw kept and nothing loaded. `kind="backfill"` sets `backfilled=True`.

- [ ] **Step 1:** Write failing tests: each validation reason; happy path writes rows with `known_at == payload.fetched_at` and a resolvable `raw_ref`; a second identical run inserts 0; empty parse gives `empty`; **two payloads where the second fails parsing → `failed`, 0 rows, 2 raw files** (Review Focus 5); **a dataset whose `parse` raises on a SOAP-fault body → `failed`, not `empty`** (Review Focus 1); backfill rows are flagged; reparse after changing the fake parser overwrites values and records a `reparse` run.
- [ ] **Step 2–4:** Run (fail), implement, run `make test-integration` and `make check` (pass).
- [ ] **Step 5:** Commit: `feat: validation, runner and CLI`.

### Task 9: Contract suite, example source and authoring commands

**Files:** Create `tests/contract/test_sources.py`, `sources/example/{__init__.py,source.yaml,scraper.py,fixtures/,expected/}`, `src/ingest/devtools/scaffold.py`, `src/ingest/devtools/record.py`, `src/ingest/devtools/template/`; Modify `src/ingest/cli.py`; Test `tests/core/test_devtools.py`.

**Produces:**
- Fixture layout: `sources/<id>/fixtures/<dataset>/<name>.raw` + `<name>.meta.json`; golden output `sources/<id>/expected/<dataset>/<name>.json` (sorted list of observations).
- Contract tests, parametrised over every discovered source and dataset, with no per-source test code:
  `test_manifest_loads`, `test_dataset_has_fixture`, `test_fixture_within_size_limit` (64 KB), `test_parse_matches_golden`, `test_parse_is_deterministic` (two calls, equal results), `test_parsed_output_validates`, `test_period_indexed_dataset_has_clock_change_fixture` (some fixture yields a local day where `periods_in_day != 96`; only when `period_indexed: true`).
- CLI: `ingest new-source <id>` (copies the template; refuses an existing id), `ingest record <source> <dataset> --date DATE --name NAME` (runs `fetch` for that local day with the real client and writes the fixture), `ingest golden <source> <dataset>` (writes expected output from fixtures).
- `sources/example`: no network; `fetch` returns a payload built from the window; one dataset, `period_indexed: true`, with a normal-day and a 100-period fixture. It is excluded from `ingest list` and from deployment by `enabled: false` in its manifest.

- [ ] **Step 1:** Write the contract tests and `tests/core/test_devtools.py` (`new-source` into a temporary root creates a loadable manifest; a second call raises; the freshly scaffolded source **fails** `test_dataset_has_fixture`; `golden` output round-trips through `test_parse_matches_golden`).
- [ ] **Step 2:** Run. Expected: fail.
- [ ] **Step 3:** Implement the commands, the template and `sources/example`.
- [ ] **Step 4:** Run `make check`. Expected: pass, with contract tests listed per dataset.
- [ ] **Step 5:** Commit: `feat: contract test suite and source authoring commands`.

### Task 10: Scope check, CI and agent instructions

**Files:** Create `src/ingest/devtools/scope.py`, `.github/workflows/ci.yml`, `.github/pull_request_template.md`, `AGENTS.md`, `CLAUDE.md`, `.claude/settings.json`, `.claude/skills/add-source/SKILL.md`; Test `tests/core/test_scope.py`.

**Produces:**
- `classify(changed: Sequence[str]) -> Literal["source", "shared"]` — `"source"` only when every path is under one single `sources/<id>/`. CLI `ingest check-scope --base REF [--allow-shared]`: exit 1 when the result is `shared` and `--allow-shared` is absent.
- CI on pull requests and pushes to `main`: job `check` (`make check`), job `integration` (database service container, `make test-integration`), job `scope` (`ingest check-scope --base origin/main`, passing `--allow-shared` only when the pull request carries the label `shared-change`), job `secrets` (gitleaks).
- `AGENTS.md`, under 120 lines: what the repository is, the map, the rules from Global Constraints each with its reason, the exact command sequence to add a source, and "never edit outside `sources/<id>/` for a source change; if the contract seems wrong, stop and say so". `CLAUDE.md` contains only `@AGENTS.md`.
- `add-source` skill: research source and terms → `ingest new-source` → fill manifest → `ingest record` (including a clock-change day when period-indexed) → write `parse` → `ingest golden` and inspect it by eye → `make check` → open a pull request with the template.
- `.claude/settings.json`: deny edits to `.github/**`, `db/**`, `tests/**`, `src/ingest/**`, `pyproject.toml`, `Makefile`; a Stop hook that runs `make check` and blocks on failure. Shared-code work uses a local override, documented in `AGENTS.md`.
- Pull request template: source and terms link, datasets and schedules, how the golden output was checked, checklist mirroring the checks table.

- [ ] **Step 1:** Write failing tests for `classify`: one source folder → `source`; two source folders → `shared`; a source file plus `src/ingest/x.py` → `shared`; empty list → `source`; `sources/__init__.py` → `shared`.
- [ ] **Step 2–4:** Run (fail), implement, write the remaining files, run `make check` (pass).
- [ ] **Step 5:** Commit: `feat: scope check, CI and agent instructions`. Pushing to GitHub waits for the candidate's go-ahead on where the repository lives.

### Task 11: OTE, added by the paved road only

**Files:** Create under `sources/ote/` only. If anything outside that folder has to change, stop, record why in `docs/friction-log.md`, and make that change as a separate `shared-change` commit.

**Interfaces consumed:** `ingest.sdk` only.

Verified facts (2026-11-30): endpoint `POST https://www.ote-cr.cz/pw-data/services/PublicDataService`, SOAP 1.1, header `SOAPAction: ""`, namespace `http://www.ote-cr.cz/schema/service/public`, no auth. Responses give a local `Date` and `PeriodIndex`; not-yet-published is HTTP 200 with an empty `<Result/>`. Confirm element names and order against `?wsdl` before writing templates.

| Dataset id | Operation | Parameters | Schedule (Europe/Prague) | Lookback | Freshness |
|---|---|---|---|---|---|
| `ida_prices` | `GetIDAPricePeriodE` | `StartDate`, `EndDate`, `Auction` in IDA1, IDA2, IDA3, `InEur=true` | `*/10 * * * *` | `P2D` | `PT12H` |
| `intraday_continuous` | `GetImPricePeriodE` | `StartDate`, `EndDate` | `*/5 * * * *` | `P1D` | `PT1H` |
| `dayahead_prices` | `GetDamPricePeriodE` | `StartDate`, `EndDate`, `PeriodResolution=PT15M` | `*/15 * * * *` | `P2D` | `P1D` |
| `imbalance_settlement` | `GetImbalanceSettlementPeriodE` | `StartDate`, `EndDate`, `Version=0` | `0 * * * *` | `P4D` | `P2D` |

Naming rule: one series per numeric response element, `variable` = snake_case of the element name, prefixed with the lower-case auction for `ida_prices` (`ida1_price`, `ida1_volume`); `area: CZ`; unit as reported (`EUR/MWh`, `CZK/MWh`, `MWh`, `MW`). All four datasets are `period_indexed: true` and convert with `period_start_utc(date, index, "Europe/Prague")`. A SOAP `Fault` element makes `parse` raise.

- [ ] **Step 1:** `ingest new-source ote`; run `make check`. Expected: contract tests for `ote` fail on missing fixtures.
- [ ] **Step 2:** Fill the manifest (terms: `https://www.ote-cr.cz/en/documentation/term-of-use`, `redistribution: false`, `rate_limit_per_minute: 30`). Write `fetch` for each dataset: one request per local day in the window.
- [ ] **Step 3:** Record, for each dataset: a normal day, the clock-change day 2026-10-25, and one not-yet-published response. Trim nothing by hand unless a fixture exceeds 64 KB.
- [ ] **Step 4:** Write `parse`; run `ingest golden ote <dataset>`; check by eye that 2026-10-25 yields 100 distinct UTC instants and that the first period of a winter day is 23:00 UTC of the previous day.
- [ ] **Step 5:** Run `make check`. Expected: pass.
- [ ] **Step 6:** End to end: `make db`, `ingest migrate`, `ingest run ote ida_prices` twice. Expected: first run `ok` with rows inserted, second run `ok` with 0 inserted. Then `ingest backfill ote dayahead_prices --from 2026-11-01 --to 2026-11-07` and confirm the rows are flagged `backfilled`.
- [ ] **Step 7:** Commit: `feat(ote): Czech market results source`. Commit `docs/friction-log.md` separately if it exists.

---

## Deviations from the design, for the candidate to confirm

- **"Expected count" validation is not implemented.** Sources publish partial days, so a count check would raise false alarms. Bounds, duplicates, alignment and declared series are checked instead; staleness is caught by the freshness alert in part 2.
- **OTE imbalance settlement fetches version 0 only.** What versions 1 and 2 mean was not verified.
- **Raw storage in part 1 is a local folder.** The S3 store arrives with the cluster in part 2, behind the same interface. The local one stays, so a junior can run a source with no cluster.
