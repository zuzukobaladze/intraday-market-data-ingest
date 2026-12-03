.PHONY: check check-deploy fmt test-integration run-dev db s3 image up down smoke chaos backfill \
	grafana proof-run ai-review

check:
	uv run ruff format --check
	uv run ruff check
	uv run mypy
	uv run lint-imports
	uv run ingest lint-sources
	uv run pytest -m "not integration and not deploy"

fmt:
	uv run ruff format
	uv run ruff check --fix

# Command-line values reach the scripts unexpanded, through PROOF_* and AI_* below: make
# would expand `$` in them, and run any $(shell ...), when exporting them itself.
unexport NAME PROMPT MODEL MINUTES BASE HEAD

# One brand-new headless Claude Code session in its own worktree; see tools/proof-run.sh.
# make proof-run NAME=<slug> PROMPT="<one line>" [MODEL=<model>] [MINUTES=120]
proof-run: export PROOF_NAME = $(value NAME)
proof-run: export PROOF_PROMPT = $(value PROMPT)
proof-run: export PROOF_MODEL = $(value MODEL)
proof-run: export PROOF_MINUTES = $(value MINUTES)
proof-run:
	$(if $(and $(value NAME),$(value PROMPT)),,$(error usage: make proof-run NAME=<slug> PROMPT="<one line>"))
	@MODEL="$$PROOF_MODEL" MINUTES="$$PROOF_MINUTES" tools/proof-run.sh "$$PROOF_NAME" "$$PROOF_PROMPT"

# Advisory review of a change against docs/review-rubric.md by one headless Claude
# session with no tools: the rubric and the change are its whole input. The change is
# HEAD against its merge base with BASE (BASE...HEAD), as in a pull request. Never a
# gate: the exit code is always 0, and when it cannot run it says why.
# make ai-review BASE=<ref> [HEAD=<ref>]
define AI_REVIEW
import json, os, shutil, subprocess, sys

RUBRIC = "docs/review-rubric.md"


def stop(why):
    print("The review could not run: " + why)
    sys.exit(0)


def git(*args):
    return subprocess.run(["git", *args], capture_output=True, check=True).stdout


base, head = os.environ.get("AI_BASE", ""), os.environ.get("AI_HEAD") or "HEAD"
if not base:
    stop("BASE is not set. Usage: make ai-review BASE=<ref> [HEAD=<ref>]")
if not shutil.which("claude"):
    stop("claude not found on PATH")
change = f"{base}...{head}"
try:
    names = git("diff", "--name-only", "-z", "--diff-filter=d", "--end-of-options", change)
    names = [n for n in names.decode().split("\0") if n]
    rubric_at = git("log", "-1", "--format=%h", "--", RUBRIC).decode().strip() or "uncommitted"
    if git("status", "--porcelain", "--", RUBRIC):
        rubric_at += ", with uncommitted changes"
    parts = [open(RUBRIC, encoding="utf-8").read(), f"# The change: {change}"]
    parts += ["## git diff --stat", git("diff", "--stat", "--end-of-options", change).decode()]
    for name in names:
        if "/expected/" in name:  # golden output, derived from the fixtures
            continue
        data = git("show", "--end-of-options", f"{head}:{name}")
        limit = 4000 if "/fixtures/" in name else 40000
        text = data.decode(errors="replace")
        body = "\n".join(f"{i:5}  {s}" for i, s in enumerate(text[:limit].splitlines(), 1))
        if b"\0" in data:
            body = f"[binary, {len(data)} bytes]"
        elif len(text) > limit:
            body += f"\n[... {len(text) - limit} more characters cut]"
        parts += [f"## {name} at {head}", body]
    modified = git("diff", "--diff-filter=M", "--end-of-options", change)
    parts += ["## Diff of files that existed at the base"]
    parts += [modified.decode(errors="replace") or "(none)"]
except subprocess.CalledProcessError as e:
    stop(f"git {' '.join(e.cmd[1:])} failed: {e.stderr.decode().strip()}")
except OSError as e:
    stop(str(e))
if not names:
    stop(f"no changed files in {change}")
print(f"change {change} ({len(names)} files); rubric {RUBRIC} at {rubric_at}", flush=True)
# Variables of a Claude Code session this is started from must not reach this one, and
# the auto-memory directory holds the maintainer's private notes.
env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE")}
env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] = "1"
cmd = ["claude", "-p", "--safe-mode", "--tools", "", "--strict-mcp-config",
       "--no-session-persistence", "--output-format", "json"]
print("command: " + " ".join(c or '""' for c in cmd), flush=True)
try:
    r = subprocess.run(cmd, input="\n\n".join(parts), text=True, env=env, timeout=1800,
                       stdout=subprocess.PIPE)
except subprocess.TimeoutExpired:
    stop("claude did not finish within 30 minutes")
try:
    out = json.loads(r.stdout)
except ValueError:
    out = {}
if r.returncode or out.get("is_error") or not out.get("result"):
    stop(f"claude exited {r.returncode}: {r.stdout.strip()[:500]}")
print("model: " + ", ".join(out.get("modelUsage") or ["unknown"]) + "\n")
print(out["result"])
endef
export AI_REVIEW

ai-review: export AI_BASE = $(value BASE)
ai-review: export AI_HEAD = $(value HEAD)
ai-review:
	@echo "ADVISORY REVIEW (not a gate)"
	@python3 -c "$$AI_REVIEW" || echo "The review could not run: python3 failed"

DEV_DATABASE_URL := postgresql://ingest:ingest@localhost:54329/ingest
export DATABASE_URL ?= $(DEV_DATABASE_URL)

# Throwaway values for the local SeaweedFS container only; not secrets. Plain `=` so a
# developer's real AWS credentials are never inherited. Only these three targets get them.
test-integration s3 run-dev: export AWS_ENDPOINT_URL_S3 = http://localhost:58333
test-integration s3 run-dev: export AWS_ACCESS_KEY_ID = ingest-dev
test-integration s3 run-dev: export AWS_SECRET_ACCESS_KEY = ingest-dev-secret
test-integration s3 run-dev: export AWS_DEFAULT_REGION = us-east-1
test-integration s3 run-dev: export INGEST_RAW_S3_BUCKET = ingest-raw
test-integration: export INGEST_REQUIRE_S3 = 1
# run-dev writes rows: never to a database a developer's own DATABASE_URL names.
run-dev: export DATABASE_URL = $(DEV_DATABASE_URL)

test-integration:
	uv run pytest -m integration

# One scheduled run of a dataset against the dev containers (make db s3): live fetch,
# payloads to the dev bucket, rows to the dev database.
# make run-dev SOURCE=<source> DATASET=<dataset>
run-dev:
	$(if $(and $(SOURCE),$(DATASET)),,$(error usage: make run-dev SOURCE=<source> DATASET=<dataset>))
	@uv run ingest migrate
	uv run ingest run $(SOURCE) $(DATASET)

db:
	@if docker inspect ingest-dev-db >/dev/null 2>&1; then \
		port=$$(docker inspect -f '{{(index .HostConfig.PortBindings "5432/tcp" 0).HostPort}}' ingest-dev-db 2>/dev/null); \
		if [ "$$port" != 54329 ]; then \
			echo "Container ingest-dev-db maps host port $$port, not 54329." >&2; \
			echo "Removing it destroys its data, so make db will not do it. To recreate it, run:" >&2; \
			echo "  docker container rm --force ingest-dev-db && make db" >&2; \
			exit 1; \
		fi; \
	fi
	@if docker inspect ingest-dev-db >/dev/null 2>&1; then docker start ingest-dev-db >/dev/null || exit 1; \
	else docker run -d --name ingest-dev-db -p 54329:5432 \
		-e POSTGRES_USER=ingest -e POSTGRES_PASSWORD=ingest -e POSTGRES_DB=ingest \
		timescale/timescaledb:2.32.0-pg18-oss >/dev/null || exit 1; fi
	@for i in $$(seq 1 60); do \
		docker exec ingest-dev-db pg_isready -h 127.0.0.1 -U ingest -d ingest -q && exit 0; sleep 1; \
	done; echo "ingest-dev-db did not accept connections within 60s" >&2; exit 1

define MAKE_BUCKET
import os, time, boto3, botocore.exceptions as e
c = boto3.client("s3", config=boto3.session.Config(s3={"addressing_style": "path"}))
b = os.environ["INGEST_RAW_S3_BUCKET"]
for _ in range(60):
    try:
        c.create_bucket(Bucket=b)
        break
    except e.ClientError as err:
        if err.response["Error"]["Code"] in ("BucketAlreadyOwnedByYou", "BucketAlreadyExists"):
            break
        time.sleep(1)
    except e.BotoCoreError:
        time.sleep(1)
else:
    raise SystemExit("ingest-dev-s3 did not accept requests within 60s")
c.put_bucket_versioning(Bucket=b, VersioningConfiguration={"Status": "Enabled"})
print(b, "versioning", c.get_bucket_versioning(Bucket=b).get("Status"))
endef
export MAKE_BUCKET

s3:
	@if docker inspect ingest-dev-s3 >/dev/null 2>&1; then \
		port=$$(docker inspect -f '{{(index .HostConfig.PortBindings "8333/tcp" 0).HostPort}}' ingest-dev-s3 2>/dev/null); \
		if [ "$$port" != 58333 ]; then \
			echo "Container ingest-dev-s3 maps host port $$port, not 58333." >&2; \
			echo "Removing it destroys its data, so make s3 will not do it. To recreate it, run:" >&2; \
			echo "  docker container rm --force ingest-dev-s3 && make s3" >&2; \
			exit 1; \
		fi; \
	fi
	@if docker inspect ingest-dev-s3 >/dev/null 2>&1; then docker start ingest-dev-s3 >/dev/null || exit 1; \
	else docker run -d --name ingest-dev-s3 -p 58333:8333 \
		-e AWS_ACCESS_KEY_ID=$(AWS_ACCESS_KEY_ID) -e AWS_SECRET_ACCESS_KEY=$(AWS_SECRET_ACCESS_KEY) \
		chrislusf/seaweedfs:4.56 server -s3 >/dev/null || exit 1; fi
	@uv run python -c "$$MAKE_BUCKET"

# Local cluster from infrastructure as code. Every kubectl, helm and Terraform call gets
# the project kubeconfig explicitly. (On destroy the tehcyx/kind provider also looks in
# ~/.kube/config for a stale `kind-ingest` context and removes only that, if present.)
# Another Terraform-compatible binary (TF=...) is untested; the lock files pin registry
# hashes from registry.terraform.io.
TF ?= terraform
CLUSTER_TF := deploy/terraform/cluster
PLATFORM_TF := deploy/terraform/platform
# The kubeconfig path comes from stage 1's output, its one source of truth.
KUBECONFIG_OUT = $(TF) -chdir=$(CLUSTER_TF) output -raw kubeconfig_path

# The application image: ingest:<git short sha>, with -dirty when the working tree has
# uncommitted or untracked files (they would be in the image), so a tag never lies.
IMAGE_TAG = $(shell git rev-parse --short HEAD)$(if $(shell git status --porcelain),-dirty)
# `ingest render-jobs` output for stage 2; var/ is git-ignored.
JOBS_FILE := var/jobs.yaml
CHART := deploy/chart/ingest
CHECK_VALUES := --set image.tag=check --set image.id=check --set s3.bucket=check \
	--set s3.endpoint=http://check:8333
# Validate against the cluster's Kubernetes version: the kind node image's tag in
# deploy/terraform/cluster/versions.tf.
K8S_VERSION = $(shell sed -n 's|.*kindest/node:v\([0-9.]*\)@.*|\1|p' $(CLUSTER_TF)/versions.tf)

image:
	@# No provenance attestation: it is new on every build, so the image ID would change
	@# and kind load would copy an unchanged image to every node again.
	docker build --provenance=false -f deploy/Dockerfile -t ingest:$(IMAGE_TAG) .

# Needs helm, kubeconform and terraform, but no cluster. kubeconform fetches the
# Kubernetes JSON schemas from GitHub.
check-deploy:
	@mkdir -p var
	uv run ingest render-jobs > var/check-jobs.yaml
	helm lint $(CHART) -f var/check-jobs.yaml $(CHECK_VALUES)
	helm template ingest $(CHART) -f var/check-jobs.yaml $(CHECK_VALUES) > var/check-chart.yaml
	@test -n "$(K8S_VERSION)" || { echo "no kindest/node version in $(CLUSTER_TF)/versions.tf" >&2; exit 1; }
	@# PrometheusRule (a Prometheus Operator CRD) has no bundled schema: skipped by name,
	@# so any other kind without a schema still fails. Its shape is asserted by the chart
	@# tests, and Prometheus loading it is checked in the cluster.
	kubeconform -strict -summary -skip PrometheusRule -kubernetes-version $(K8S_VERSION) \
		var/check-chart.yaml
	$(TF) fmt -check -recursive deploy/terraform
	$(TF) -chdir=$(CLUSTER_TF) init -input=false -backend=false >/dev/null
	$(TF) -chdir=$(CLUSTER_TF) validate
	$(TF) -chdir=$(PLATFORM_TF) init -input=false -backend=false >/dev/null
	$(TF) -chdir=$(PLATFORM_TF) validate
	uv run pytest -m deploy

# An interrupted `make up` (for example a Helm release left in pending-install) is
# recovered with `make down && make up`.
up:
	TF=$(TF) deploy/scripts/preflight.sh
	@mkdir -p var
	uv run ingest render-jobs > $(JOBS_FILE)
	$(MAKE) --no-print-directory image IMAGE_TAG=$(IMAGE_TAG)
	$(TF) -chdir=$(CLUSTER_TF) init -input=false
	$(TF) -chdir=$(CLUSTER_TF) apply -input=false -auto-approve
	kind load docker-image ingest:$(IMAGE_TAG) --name ingest
	$(TF) -chdir=$(PLATFORM_TF) init -input=false
	kc=$$($(KUBECONFIG_OUT)) && id=$$(docker image inspect -f '{{.Id}}' ingest:$(IMAGE_TAG)) && \
	$(TF) -chdir=$(PLATFORM_TF) apply -input=false -auto-approve -var kubeconfig_path="$$kc" \
		-var image_tag=$(IMAGE_TAG) -var image_id="$$id" -var jobs_file="$(abspath $(JOBS_FILE))" && \
	kubectl --kubeconfig "$$kc" -n ingest wait cluster/ingest-db --for=condition=Ready --timeout=10m && \
	deploy/scripts/smoke.sh "$$kc"

# Operational runs against the cluster `make up` built: one-off Jobs made from the
# installed CronJobs; nothing is installed.
smoke:
	@kc=$$($(KUBECONFIG_OUT)) && deploy/scripts/smoke.sh "$$kc"

# Stops the worker hosting the database primary for about two minutes; restarts it.
chaos:
	@kc=$$($(KUBECONFIG_OUT)) && deploy/scripts/chaos.sh "$$kc"

# make backfill SOURCE=ote DATASET=dayahead_prices FROM=2026-11-02 TO=2026-11-08
backfill:
	$(if $(and $(SOURCE),$(DATASET),$(FROM),$(TO)),,$(error usage: make backfill SOURCE=<source> DATASET=<dataset> FROM=YYYY-MM-DD TO=YYYY-MM-DD))
	@kc=$$($(KUBECONFIG_OUT)) && bash -c '. deploy/scripts/smoke.sh && kc=$$0 && backfill "$$@"' \
		"$$kc" "$(SOURCE)" "$(DATASET)" "$(FROM)" "$(TO)"

# Port-forwards Grafana until Ctrl-C. The password is never printed, only how to read it.
GRAFANA_PORT ?= 3000
grafana:
	@kc=$$($(KUBECONFIG_OUT)) && \
	echo "Grafana: http://127.0.0.1:$(GRAFANA_PORT) as user admin (Ctrl-C stops the port-forward)" && \
	echo "Password: kubectl --kubeconfig $$kc -n monitoring get secret grafana-admin -o jsonpath='{.data.admin-password}' | base64 -d; echo" && \
	kubectl --kubeconfig "$$kc" -n monitoring port-forward svc/monitoring-grafana $(GRAFANA_PORT):80

# Reverse order. Stage 2 lives inside the cluster, so it is skipped when the cluster is
# gone, and a failed stage-2 destroy still tears the cluster down. Destroy needs no jobs
# list or image, hence /dev/null and none.
down:
	$(TF) -chdir=$(CLUSTER_TF) init -input=false >/dev/null
	@kc=$$($(KUBECONFIG_OUT) 2>/dev/null); \
	if [ -n "$$kc" ] && [ -f "$$kc" ] && kind get clusters 2>/dev/null | grep -qx ingest; then \
		$(TF) -chdir=$(PLATFORM_TF) init -input=false >/dev/null && \
		$(TF) -chdir=$(PLATFORM_TF) destroy -input=false -auto-approve -var kubeconfig_path="$$kc" \
			-var image_tag=$(IMAGE_TAG) -var image_id=none -var jobs_file=/dev/null || \
		echo "warning: stage-2 destroy failed; destroying the cluster anyway" >&2; \
	fi
	$(TF) -chdir=$(CLUSTER_TF) destroy -input=false -auto-approve
