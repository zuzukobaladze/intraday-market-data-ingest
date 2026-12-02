.PHONY: check fmt test-integration db s3 up down

check:
	uv run ruff format --check
	uv run ruff check
	uv run mypy
	uv run lint-imports
	uv run ingest lint-sources
	uv run pytest -m "not integration"

fmt:
	uv run ruff format
	uv run ruff check --fix

export DATABASE_URL ?= postgresql://ingest:ingest@localhost:54329/ingest

# Throwaway values for the local SeaweedFS container only; not secrets. Plain `=` so a
# developer's real AWS credentials are never inherited. Only these two targets get them.
test-integration s3: export AWS_ENDPOINT_URL_S3 = http://localhost:58333
test-integration s3: export AWS_ACCESS_KEY_ID = ingest-dev
test-integration s3: export AWS_SECRET_ACCESS_KEY = ingest-dev-secret
test-integration s3: export AWS_DEFAULT_REGION = us-east-1
test-integration s3: export INGEST_RAW_S3_BUCKET = ingest-raw
test-integration: export INGEST_REQUIRE_S3 = 1

test-integration:
	uv run pytest -m integration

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
TF ?= terraform
CLUSTER_TF := deploy/terraform/cluster
PLATFORM_TF := deploy/terraform/platform
# The kubeconfig path comes from stage 1's output, its one source of truth.
KUBECONFIG_OUT = $(TF) -chdir=$(CLUSTER_TF) output -raw kubeconfig_path

# An interrupted `make up` (for example a Helm release left in pending-install) is
# recovered with `make down && make up`.
up:
	TF=$(TF) deploy/scripts/preflight.sh
	$(TF) -chdir=$(CLUSTER_TF) init -input=false
	$(TF) -chdir=$(CLUSTER_TF) apply -input=false -auto-approve
	$(TF) -chdir=$(PLATFORM_TF) init -input=false
	kc=$$($(KUBECONFIG_OUT)) && \
	$(TF) -chdir=$(PLATFORM_TF) apply -input=false -auto-approve -var kubeconfig_path="$$kc" && \
	kubectl --kubeconfig "$$kc" -n ingest wait cluster/ingest-db --for=condition=Ready --timeout=10m

# Reverse order. Stage 2 lives inside the cluster, so it is skipped when the cluster is
# gone, and a failed stage-2 destroy still tears the cluster down.
down:
	$(TF) -chdir=$(CLUSTER_TF) init -input=false >/dev/null
	@kc=$$($(KUBECONFIG_OUT) 2>/dev/null); \
	if [ -n "$$kc" ] && [ -f "$$kc" ] && kind get clusters 2>/dev/null | grep -qx ingest; then \
		$(TF) -chdir=$(PLATFORM_TF) init -input=false >/dev/null && \
		$(TF) -chdir=$(PLATFORM_TF) destroy -input=false -auto-approve -var kubeconfig_path="$$kc" || \
		echo "warning: stage-2 destroy failed; destroying the cluster anyway" >&2; \
	fi
	$(TF) -chdir=$(CLUSTER_TF) destroy -input=false -auto-approve
