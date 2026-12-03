# Part 2: Cluster, Deployment, Monitoring and Chaos Test — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `make up` brings the whole system up on a laptop from infrastructure as code, the OTE datasets run as CronJobs rendered from their manifests, and `make chaos` stops a worker node and shows ingestion continuing with no lost or duplicate data.

**Architecture:** Terraform in two stages: stage 1 creates a `kind` cluster, stage 2 installs everything in it with Helm. PostgreSQL runs under CloudNativePG (3 instances, synchronous quorum of 1) with TimescaleDB mounted as an extension image; raw payloads go to SeaweedFS through the S3 API. One local chart renders a CronJob per enabled dataset from a list that `ingest render-jobs` produces from the manifests at deploy time, so a new source never touches `deploy/`.

**Tech Stack:** kind (Kubernetes 1.35 or later), Terraform with the `tehcyx/kind`, `hashicorp/helm`, `hashicorp/kubernetes` and `hashicorp/random` providers, Helm 3, CloudNativePG 1.30 or later, `ghcr.io/cloudnative-pg/postgresql:18-system-trixie` with the `ghcr.io/cloudnative-pg/timescaledb-oss` extension image, SeaweedFS, kube-prometheus-stack, `burningalchemist/sql_exporter`, boto3, kubeconform.

**Spec:** `docs/design/2026-11-30-intraday-ingest-design.md` (sections 2, 7.2, 7.4, 7.5, 11). Where part 1 changed the design (ledger rulings), the code on `main` is the authority; the design document is corrected in part 3.

**This is part 2 of 3.** Part 3 (ČEPS, ENTSO-E or JAO, advisory AI review, proof runs, rejected pull requests, README, decision records, design corrections) follows.

## Prerequisites (the candidate does these once; agents do not install software)

- [ ] Install `kind`, `helm`, `terraform`, `kubeconform` (Homebrew: `brew install kind helm kubeconform` and `brew install hashicorp/tap/terraform`). `kubectl` and Docker are already present.
- [ ] Docker's memory limit is 7.75 GiB today. Raise it to 10 GiB if the measurement in Task 7 shows less than 1 GiB of headroom.
- [ ] Keep `.claude/settings.local.json` (the maintainer override) for this part: everything here is shared code.

## Global Constraints

- Cluster: `kind`, 1 control-plane + 3 workers, cluster name `ingest`. Node containers are therefore `ingest-control-plane`, `ingest-worker`, `ingest-worker2`, `ingest-worker3`.
- On this machine never stop, remove, restart or connect to any Docker container other than those four, `ingest-dev-db` and `ingest-dev-s3`.
- Infrastructure as code is Terraform in two stages (cluster, then everything in it) and Helm for releases. Nothing is applied with a bare `kubectl apply` except inside test and chaos scripts.
- Database: CloudNativePG, 3 instances, TimescaleDB open-source edition, hypertables only. No custom database image: the extension image is mounted by the operator.
- One TimescaleDB version across development container, CI and cluster. If the extension image's newest tag differs from `2.31.2`, change the `make db` and CI image to match it.
- Raw storage: SeaweedFS behind the plain S3 API, bucket versioning on. Any S3 endpoint must replace it by configuration only (endpoint, bucket, credentials).
- Scheduling: one CronJob per enabled source and dataset, rendered from manifests. No CronJob is written by hand. `concurrencyPolicy: Forbid`, a starting deadline, bounded retries.
- Adding a source touches only `sources/<id>/`. No file under `deploy/`, `.github/` or the chart changes when a source is added.
- Monitoring: trimmed kube-prometheus-stack. Two alerts: a CronJob has not succeeded recently; a series is staler than its target. Freshness is read from the database by an off-the-shelf SQL exporter.
- Secrets: Kubernetes Secrets created from generated or untracked values. No secret in git, in the image, or in Terraform files that are tracked. Source secrets use the `INGEST_SECRET_` prefix.
- `make up` creates everything with one command. `make down` removes it. Target footprint: 8 GB of memory.
- The demo needs no secret and no paid account to produce data.
- Raw payloads are never modified after writing. `known_at` is the fetch time. Every datetime is timezone-aware.
- `make check` stays as it is and needs no cluster tools. Deployment checks live in `make check-deploy`.
- Pin every chart, image and provider to an exact version in one place per kind (`deploy/terraform/*/versions.tf`, `deploy/terraform/platform/variables.tf`). Resolve the current stable version when the task runs and write the version into the report.

## Review Focus

1. **Node with the database primary dies during a load.** The run fails with nothing half-loaded; the retry or the next run inserts each row once. → Task 7 (`make chaos` asserts no duplicate keys and no gap).
2. **A retried run writes the same raw key again.** The S3 store refuses to overwrite and the first bytes survive. → Task 3 (`test_put_twice_keeps_first_bytes` on both stores).
3. **A source or dataset id that is not a valid CronJob name** (underscore, over 52 characters, two ids that map to one name). → Task 5 (`render-jobs` tests).
4. **Schedules missed while a node or the control plane is away.** A run starting up to 5 minutes late still starts; later than that it is skipped and the next run's lookback fills the gap. → Task 5 (rendered spec) and Task 7 (gap check).
5. **Local-time schedules across a clock change.** CronJobs carry `timeZone` from the manifest, never a UTC translation. → Task 5 (`test_cronjob_carries_manifest_timezone`).
6. **Migration and CronJobs racing on upgrade.** The migrate Job is a pre-install and pre-upgrade hook and `ingest migrate` holds the advisory lock; a CronJob that starts against the old schema fails and is retried. → Task 5.

## File Structure

```
deploy/
  Dockerfile                      one image, non-root, entrypoint `ingest`
  terraform/cluster/              stage 1: kind cluster, writes kubeconfig
  terraform/platform/             stage 2: operator, database, object store, monitoring, ingest release
  chart/ingest/                   local chart: migrate Job, CronJobs, alert rules, dashboard
  scripts/preflight.sh            tools and memory check used by `make up`
  scripts/smoke.sh                waits for one run and prints row counts
  scripts/chaos.sh                `make chaos`
src/ingest/rawstore.py            + S3RawStore, from_env
src/ingest/devtools/jobs.py       render-jobs
db/migrations/0004_series_freshness.sql
tests/core/test_rawstore.py       both stores through one suite
tests/deploy/                     chart rendering tests (need `helm`; marker `deploy`)
docs/evidence/                    saved outputs: chaos run, memory, alert firing
.github/workflows/deploy.yml      check-deploy; end-to-end on kind for shared changes
```

---

### Task 1: Close the items parked by part 1

**Files:** `tests/contract/checks.py`, `src/ingest/devtools/source_lint.py`, `src/ingest/manifest.py`, `src/ingest/cli.py`, `src/ingest/runner.py`, `AGENTS.md`, `.claude/skills/add-source/SKILL.md`, `.github/pull_request_template.md`, and their tests.

- [ ] **Step 1:** `fetch_covers_the_scheduled_window`: the minimum request count becomes local days in the window × requests per day, where requests per day is the number of `normal`, `normal-2`, … fixtures of the dataset. Test: a copy of a three-request dataset that fetches only the first day fails.
- [ ] **Step 2:** Source lint allows only `from xml.sax.saxutils import escape, quoteattr`; `import xml.sax.saxutils` and any other name from it are rejected. Tests for the three forms.
- [ ] **Step 3:** The manifest rejects a `schedule` that is not five fields with values in range (minute 0–59, hour 0–23, day 1–31, month 1–12, weekday 0–7; `*`, lists, ranges and `/step` allowed). Test: `99 99 99 99 99` and a six-field expression are rejected; all schedules in `sources/` pass.
- [ ] **Step 4:** A failed reparse reports the real `payloads_skipped` count. Test.
- [ ] **Step 5:** Documents: the second local run inserts 0 rows "unless the provider published new values in between"; the rate-limit check is described with its limit (it applies when the schedule is `*/N` or one minute per hour). Keep AGENTS.md's length.
- [ ] **Step 6:** `make check` and `make test-integration` green. Commit: `fix: items parked by the part 1 review`.

### Task 2: Cluster and database (retires the two largest risks first)

**Files:** Create `deploy/terraform/cluster/{main.tf,versions.tf,outputs.tf}`, `deploy/terraform/platform/{main.tf,versions.tf,variables.tf,database.tf}`, `deploy/scripts/preflight.sh`; modify `Makefile`, `.gitignore`.

**Produces:**
- `make up` (so far): preflight, `terraform apply` in `cluster`, then in `platform`. `make down`: destroy in reverse order. Terraform state and the kubeconfig are local and git-ignored; `platform` reads the kubeconfig path from a variable that `make up` passes.
- Namespace `ingest`. CloudNativePG operator in `cnpg-system`. A `Cluster` named `ingest-db` in `ingest`: 3 instances, required pod anti-affinity on hostname, `synchronous: {method: any, number: 1}`, `shared_preload_libraries: [timescaledb]`, `timescaledb.telemetry_level: 'off'`, the `timescaledb-oss` extension image, small resource requests (128Mi request, 384Mi limit per instance, `shared_buffers` 64MB), 1Gi storage each.
- The `timescaledb` extension exists in the application database before any migration runs (the application user is not a superuser).
- The application connection string is in Secret `ingest-db-app`, key `uri`, pointing at the read-write service.

- [ ] **Step 1:** `preflight.sh` exits non-zero with one line per problem: a missing tool (`docker`, `kind`, `kubectl`, `helm`, `terraform`), Docker memory under 7 GiB, or a kind cluster named `ingest` that Terraform state does not know about.
- [ ] **Step 2:** Stage 1: `kind_cluster` with 1 control-plane and 3 workers on a pinned node image at Kubernetes 1.35 or later. `terraform validate` passes; `make up` creates four nodes, all `Ready`.
- [ ] **Step 3:** Stage 2: operator release, then the `Cluster`. Verify, and paste into the report: three instances `Ready` on three different workers; `select extversion from pg_extension where extname = 'timescaledb'` returns a version; the licence setting shows the Apache edition (`show timescaledb.license` is `apache`).
- [ ] **Step 4:** Apply the migrations from the laptop through a port-forward (`uv run ingest migrate`) to prove 0001–0003 apply on this database, then destroy and recreate once to prove `make down` then `make up` is repeatable.
- [ ] **Step 5:** Failover by hand: delete the primary pod; a replica is promoted and the `-rw` service answers again. Record how long it took.
- [ ] **Step 6:** Commit: `feat(deploy): kind cluster and database under Terraform`.

**Time box and fallbacks (decide inside the task, write the choice in the report):** if the extension image cannot be mounted on kind on arm64 after half a day, build an operand image `FROM ghcr.io/cloudnative-pg/postgresql:18-…` that installs the `timescaledb-2-oss-postgresql-18` package, load it with `kind load docker-image`, and record the deviation from "no custom image". If that also fails, stop and report.

### Task 3: S3 raw store

**Files:** Modify `src/ingest/rawstore.py`, `src/ingest/cli.py`, `pyproject.toml` (add `boto3`; dev: `boto3-stubs[s3]`), `Makefile`, `.github/workflows/ci.yml`; rework `tests/core/test_rawstore.py`.

**Interfaces:**
- Consumes: `RawStore` Protocol (`put(…, *, kind)`, `list(…)`), `encode_sidecar`, `decode_payload`, `RawStoreError`.
- Produces: `class S3RawStore` with `__init__(self, bucket: str, client: S3Client | None = None)`, same `put` and `list` signatures and the same key layout as `FsRawStore` (`{source}/{dataset}/{Y/m/d}/{run_id}-{seq}.raw` and `.meta.json`). `def from_env(environ: Mapping[str, str]) -> RawStore`: `INGEST_RAW_S3_BUCKET` set → `S3RawStore`; otherwise `FsRawStore(INGEST_RAW_DIR or "var/raw")`. Endpoint, region and credentials come from boto3's standard variables (`AWS_ENDPOINT_URL_S3`, `AWS_DEFAULT_REGION`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`). `cli.py` calls `from_env`.
- `make s3`: container `ingest-dev-s3` (SeaweedFS `server -s3`, pinned tag) on host port 58333, same safety rules as `make db`; creates bucket `ingest-raw` with versioning enabled. `make test-integration` exports the variables for it.

- [ ] **Step 1:** Turn the existing raw-store tests into one suite parametrised over a `store` fixture: `FsRawStore` always; `S3RawStore` under the `integration` marker against `ingest-dev-s3`, each test in its own key prefix. Add:

```python
def test_put_twice_keeps_first_bytes(store):
    store.put("a", "d", payload(b"first"), run_id=1, seq=0, kind="scheduled")
    with pytest.raises(RawStoreError):
        store.put("a", "d", payload(b"second"), run_id=1, seq=0, kind="scheduled")
    assert [p.content for _, p, _ in store.list("a", "d", DAY_START, DAY_END)] == [b"first"]
```

  (adapt the tuple shape to what `list` yields today). Run: S3 cases fail with `S3RawStore` undefined.
- [ ] **Step 2:** Implement `S3RawStore`. Sidecar first, then content, as in the filesystem store. Write-once: `put_object` with `IfNoneMatch="*"`; if the endpoint answers that the condition is not implemented, fall back to `head_object` then `put_object` and leave a `shortcut:` comment naming the race and that bucket versioning is the safety net. `list` pages through `list_objects_v2` per day prefix and validates the sha256 like the filesystem store. Any `botocore` error becomes `RawStoreError` without credentials in the message.
- [ ] **Step 3:** `from_env` with tests for both branches and for a bucket set without an endpoint (allowed: real AWS).
- [ ] **Step 4:** CI `integration` job starts SeaweedFS as a second service. `make check` and `make test-integration` green. Commit: `feat: S3 raw store`.

### Task 4: Object store in the cluster

**Files:** Create `deploy/terraform/platform/objectstore.tf`; modify `variables.tf`.

**Produces:** SeaweedFS in namespace `ingest`, reachable inside the cluster at one S3 endpoint URL (a Terraform output). Bucket `ingest-raw` with versioning enabled, created by a Job. Access key and secret generated by `random_password` and stored in Secret `ingest-s3` (keys `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`).

- [ ] **Step 1:** Replicated layout: 3 masters, 3 volume servers with replication so every object is on two different nodes, 2 filers with the S3 gateway, pods spread across workers, small resource limits. Verify with a throwaway pod: put an object, delete one volume-server pod, get the object back unchanged.
- [ ] **Step 2:** Bucket Job: creates the bucket, enables versioning, and is safe to re-run. Verify `get-bucket-versioning` answers `Enabled`.
- [ ] **Step 3:** Run `tests/core/test_rawstore.py` S3 cases against the in-cluster endpoint through a port-forward, once, and paste the result.
- [ ] **Step 4:** Commit: `feat(deploy): replicated object store`.

**Time box and fallback:** if the replicated layout is not stable after half a day, deploy a single instance with a persistent volume, and write the limit into the report in these words: "the demo object store is one instance; losing its node loses the raw log until the node returns; production uses an external S3 endpoint". Task 7's chaos test must then avoid the node that hosts it and say so in its output.

### Task 5: Image, job rendering, chart, first run in the cluster

**Files:** Create `deploy/Dockerfile`, `.dockerignore`, `src/ingest/devtools/jobs.py`, `deploy/chart/ingest/{Chart.yaml,values.yaml,templates/cronjobs.yaml,templates/migrate-job.yaml,templates/_helpers.tpl}`, `deploy/terraform/platform/ingest.tf`, `tests/core/test_jobs.py`, `tests/deploy/test_chart.py`; modify `src/ingest/cli.py`, `Makefile`, `pyproject.toml` (marker `deploy`).

**Interfaces:**
- `ingest render-jobs [--all]` prints YAML: `jobs:` a list of `{name, source, dataset, schedule, timezone, intervalSeconds}` for every dataset of every enabled source (`--all` includes disabled ones). `name` is `"{source}-{dataset}"` with `_` replaced by `-`. `intervalSeconds` is the schedule's period when it is `*/N` minutes or one fixed minute per hour, else `null`. A name over 52 characters, or two datasets mapping to one name, is a one-line error and exit 2.
- Image: `python:3.13-slim` base, `uv sync --locked --no-dev`, runs as a non-root user, `ENTRYPOINT ["ingest"]`, contains `src/ingest`, `sources` (without `fixtures/` and `expected/`) and `db/migrations`. `make image` builds `ingest:<git short sha>`; `make up` loads it into kind and passes the tag to stage 2.
- Chart values: `image.repository`, `image.tag`, `jobs` (the rendered list), `database.secretName`, `s3.bucket`, `s3.endpoint`, `s3.secretName`, `sourceSecretsName` (optional Secret loaded with `envFrom`), `probe.enabled`.
- Each CronJob: `schedule` and `timeZone` from the job, `concurrencyPolicy: Forbid`, `startingDeadlineSeconds: 300`, `backoffLimit: 2`, `activeDeadlineSeconds: 600`, `ttlSecondsAfterFinished: 3600`, history limits 3 and 3, `restartPolicy: Never`, args `["run", source, dataset]`, `DATABASE_URL` from the database Secret, S3 variables from values and the S3 Secret, resource requests and limits, labels `ingest/source` and `ingest/dataset`.
- Migrate Job: `ingest migrate` as a `pre-install,pre-upgrade` hook.
- When `probe.enabled`, one extra CronJob `probe-example-prices` with `suspend: true` that runs the offline `example` source (used by smoke and chaos, needs no network).

- [ ] **Step 1:** `render-jobs` tests first: enabled only by default; underscore to hyphen; over-long name and colliding names exit 2 with the offending ids in the message; `intervalSeconds` for `*/10 * * * *` is 600, for `0 * * * *` is 3600, for `0 13 * * *` is null.
- [ ] **Step 2:** Chart tests (`tests/deploy/test_chart.py`, marker `deploy`, run `helm template` with a fixture jobs list): one CronJob per job and no others except the probe; every CronJob has `Forbid`, the starting deadline, the retry bound; `test_cronjob_carries_manifest_timezone`; no container runs as root; no literal secret value appears in the rendered output; the migrate Job carries both hook annotations. Then write the chart.
- [ ] **Step 3:** `make check-deploy`: `helm lint`, `helm template … | kubeconform -strict` (skipping kinds without a bundled schema), `terraform fmt -check -recursive deploy/terraform`, `terraform validate` in both stages, `pytest -m deploy`.
- [ ] **Step 4:** Stage 2 installs the chart with `jobs` taken from `ingest render-jobs` run by `make up` (written to a git-ignored file). A sensitive Terraform variable `source_secrets` (map, default empty, set only in an untracked `terraform.tfvars`) becomes Secret `ingest-source-secrets`, which the chart loads with `envFrom` when the map is not empty. Confirm no file under `deploy/` or the chart names `ote`.
- [ ] **Step 5:** In the cluster: the migrate Job completed; four OTE CronJobs exist; trigger one with `kubectl create job --from=cronjob/ote-ida-prices …` and paste its log line (`outcome=ok`, rows inserted), a second run (`rows_inserted=0` or only newly published values), a row count from the database, and one raw object key from the bucket.
- [ ] **Step 6:** Commit: `feat(deploy): image, job rendering and chart`.

### Task 6: Freshness in the database, monitoring and alerts

**Files:** Create `db/migrations/0004_series_freshness.sql`, `deploy/terraform/platform/monitoring.tf`, `deploy/chart/ingest/templates/{alerts.yaml,dashboard.yaml}`, `deploy/chart/ingest/dashboards/ingest.json`; modify `src/ingest/db.py` (`sync_series` writes `freshness`), `tests/core/test_db.py`, `tests/deploy/test_chart.py`.

**Interfaces:**
- Migration 0004: `alter table series add column freshness interval;` and a view `series_staleness(source, dataset, area, variable, age_seconds, target_seconds)` where `age_seconds` is `now()` minus the newest `known_at` of the series (the last time a new value was learned) and `target_seconds` is the manifest's `freshness`. `sync_series` sets `freshness` on insert and updates it when the manifest changes (freshness, unlike unit, may change).
- SQL exporter metrics from that view: `ingest_series_age_seconds` and `ingest_series_freshness_target_seconds`, labels `source, dataset, area, variable`. It connects as role `exporter`, declared in the `Cluster`'s managed roles (`database.tf`) as a member of `pg_read_all_data` with a generated password; no grant goes into a migration.
- Alerts (a `PrometheusRule` in the chart, rendered from `jobs`): `IngestCronJobNotSucceeding` when `time() - kube_cronjob_status_last_successful_time` exceeds 3 × `intervalSeconds` (floor 15 minutes; 26 hours when `intervalSeconds` is null) for a CronJob labelled `ingest/source`; `IngestSeriesStale` when `ingest_series_age_seconds > ingest_series_freshness_target_seconds` for 10 minutes.
- kube-prometheus-stack trimmed: no etcd, scheduler, controller-manager or kube-proxy scraping; one Prometheus replica with 6 hours of retention and no persistent volume; Alertmanager with a null receiver; Grafana with the sidecar loading one dashboard: runs by outcome, rows inserted, series age against target, database replication state.

- [ ] **Step 1:** Integration tests first: after `sync_series` and a load, `series_staleness` returns one row per series with the manifest's target; changing `freshness` in the manifest updates the target without raising; a series with no rows has a null age. Then the migration and the `sync_series` change. Leave a `shortcut:` comment in the view if it scans all chunks, naming when to add a per-series last-change column.
- [ ] **Step 2:** Chart test: one `IngestCronJobNotSucceeding` rule per job with the threshold rule above; one `IngestSeriesStale` rule per job (selecting its source and dataset) plus one `absent()` rule, none for the probe (corrected in the final review). Then the templates.
- [ ] **Step 3:** Stage 2 installs the stack, the exporter and the CloudNativePG pod monitor. In the cluster: both metrics are present in Prometheus; the dashboard loads.
- [ ] **Step 4:** Prove each alert fires: suspend `ote-intraday-continuous` and wait until `IngestCronJobNotSucceeding` is firing (about 15 minutes); set one series' `freshness` to one second in the database until `IngestSeriesStale` is firing. Save the alert listing from the Prometheus API to `docs/evidence/alerts-<date>.txt`, then restore.
- [ ] **Step 5:** `make check`, `make test-integration`, `make check-deploy` green. Commit: `feat: freshness view, monitoring and alerts`.

### Task 7: One command, smoke test, footprint, chaos test

**Files:** Create `deploy/scripts/{smoke.sh,chaos.sh}`; modify `Makefile`, `deploy/scripts/preflight.sh`; create `docs/evidence/{chaos-<date>.txt,footprint-<date>.txt}`.

**Produces:** `make up` (preflight → image → stage 1 → load image → render jobs → stage 2 → smoke), `make smoke`, `make chaos`, `make backfill`, `make grafana` (port-forward and print the URL and how to read the generated password), `make down`.

- [ ] **Step 1:** `smoke.sh`: creates a Job from `probe-example-prices`, waits for it, and exits non-zero unless the database holds its rows and the bucket holds its raw objects. Prints the counts.
- [ ] **Step 2:** From nothing: `make down; make up` completes without a manual step. Record wall-clock time.
- [ ] **Step 3:** Footprint: with everything running and the OTE CronJobs having fired at least once, save `docker stats --no-stream` for the four node containers and the total to `docs/evidence/footprint-<date>.txt`. If the total is over 7 GiB, lower limits or replica counts of monitoring first, never the database's three instances; write what was changed.
- [ ] **Step 4:** `chaos.sh`, each step printed with a timestamp, exit non-zero on any failed assertion:
  1. Record the row count, the newest `known_at`, and which worker hosts the database primary.
  2. `docker stop` that worker (only a container named `ingest-worker*`).
  3. Assert a new primary is serving within 120 seconds.
  4. Run the probe Job and one OTE Job on the remaining nodes; assert both succeed and rows were written while the node is down.
  5. `docker start` the worker; assert three database instances are healthy again within 300 seconds.
  6. Run the Jobs again. Assert: no `(series_id, delivery_start, known_at)` appears twice; every delivery period the probe source produced before the stop is still present; the latest run of each dataset is `ok` or `empty`. Print every `ingest_run` row from the outage window with its outcome.
  7. Print a five-line summary: node stopped, failover seconds, runs during the outage, rows before and after, verdict.
- [ ] **Step 5:** Run `make chaos` three times in a row; all three pass. Save one full output to `docs/evidence/chaos-<date>.txt`.
- [ ] **Step 6:** `make backfill SOURCE=… DATASET=… FROM=… TO=…` launches a one-off Job with the same image, environment and resources as that dataset's CronJob and the arguments `backfill <source> <dataset> --from … --to …`. Verify with `ote dayahead_prices` for one past week: the Job succeeds and its rows are flagged `backfilled`.
- [ ] **Step 7:** Commit: `feat(deploy): one-command bring-up, smoke, chaos test and backfill`.

### Task 8: Deployment checks in CI and contributor documents

**Files:** Create `.github/workflows/deploy.yml`; modify `AGENTS.md`, `.github/pull_request_template.md` (only if a line is now wrong), `tests/core/test_scope.py`.

- [ ] **Step 1:** Workflow `deploy.yml`: job `check-deploy` on every pull request and push to `main` (installs pinned `helm`, `terraform`, `kubeconform`; runs `make check-deploy`). Job `e2e` on pushes to `main`, on manual dispatch, and on pull requests carrying the `shared-change` label: `make up`, `make smoke`, `make chaos`, and on failure uploads pod logs. Same hygiene as `ci.yml` (timeouts, no persisted credentials, least permissions, concurrency).
- [ ] **Step 2:** Run `actionlint` on the workflow from its official container, as in part 1.
- [ ] **Step 3:** Test that a change adding `sources/new/…` only is still classified as a source change, and that any path under `deploy/` is shared.
- [ ] **Step 4:** `AGENTS.md`: add `deploy/` to the map (one line), the commands `make up`, `make chaos`, `make check-deploy` to "Useful commands", and one sentence that a merged source is scheduled automatically from its manifest with no deployment change. Nothing else.
- [ ] **Step 5:** All four suites green (`make check`, `make test-integration`, `make check-deploy`, `make up && make chaos`). Commit: `ci: deployment checks and end-to-end workflow`.

---

## Deviations from the design, for the candidate to confirm

- **Three namespaces instead of one** (`cnpg-system`, `ingest`, `monitoring`), the charts' defaults.
- **The CronJob list is generated at deploy time by `ingest render-jobs`,** not read by the chart from the source folders. Helm can only read files inside the chart, and copying manifests into it would mean a second place to keep in step.
- **Freshness is measured as "time since a new value was last learned for the series"** and compared with the manifest's `freshness`. It needs one new nullable column on `series` (migration 0004), which is shared schema, not a per-source migration.
- **The alert has no receiver.** Alerts are shown firing in Prometheus and Alertmanager; routing to a pager or chat is the operator's choice and is documented in part 3.
- **The object store is replicated (8 small pods)** so that losing a node does not lose the raw log. The single-instance fallback is allowed only with the stated limit.
- **Not built here:** backups of the database to object storage, network policies, an ingress, the OpenShift path. Part 3's README lists them as the production gap.
- **CI's end-to-end job has never run** until the repository has a remote; the same holds for part 1's workflows.
