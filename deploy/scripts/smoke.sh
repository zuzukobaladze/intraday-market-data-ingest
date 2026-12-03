#!/usr/bin/env bash
# Smoke test of a running cluster: runs the probe CronJob (the offline `example` source)
# once and checks that the database holds its rows and the bucket its raw objects.
#   deploy/scripts/smoke.sh KUBECONFIG
# Sourced by chaos.sh and `make backfill` for its helpers: one-off Jobs made from a
# CronJob's template (same image, env, resources, security context), SQL on the primary.
# Every kubectl call names the given kubeconfig; nothing here reads a Secret value.
set -euo pipefail

NS=ingest
PROBE=probe-example-prices

log() { printf '%s %s\n' "$(date -u +%H:%M:%S)" "$*"; }
k() { kubectl --kubeconfig "$kc" "$@"; }

need_kubeconfig() { # SCRIPT ARG
	if [ -z "${2:-}" ]; then
		echo "usage: $1 KUBECONFIG" >&2
		exit 2
	fi
	if [ ! -f "$2" ]; then
		echo "$1: kubeconfig $2 not found; is the cluster up (make up)?" >&2
		exit 2
	fi
	kc=$2
}

# need_num NAME VALUE...: fails the script unless every VALUE is a non-negative integer
# (an empty value means a query printed nothing).
need_num() {
	local name=$1 v
	shift
	for v in "$@"; do
		case $v in '' | *[!0-9]*)
			log "FAIL: $name: expected a number, got '$v'"
			exit 1
			;;
		esac
	done
}

# json_list ARG...: the arguments as a JSON array of strings.
json_list() {
	local a
	for a in "$@"; do jq -n --arg a "$a" '$a'; done | jq -cs .
}

# start_job CRONJOB NAME [FILTER [VALUE]]: creates Job NAME from the CronJob's template;
# FILTER is a jq program that edits the Job and sees VALUE (JSON) as $v. The Job is not
# owned by the CronJob, so the CronJob's history limit never deletes it (or pushes out
# its scheduled Jobs); ttlSecondsAfterFinished does.
start_job() {
	k -n "$NS" create job "$2" --from="cronjob/$1" --dry-run=client -o json |
		jq --argjson v "${4:-null}" "del(.metadata.ownerReferences) | ${3:-.}" | k -n "$NS" create -f - >/dev/null
}

# Container args replaced by VALUE; command replaced by VALUE (and args dropped).
SET_ARGS='.spec.template.spec.containers[0].args = $v'
SET_COMMAND='.spec.template.spec.containers[0] |= (.command = $v | del(.args))'

# wait_job NAME TIMEOUT_SECONDS: 0 when the Job completes; 1, with its last log lines,
# when it fails or the time runs out.
wait_job() {
	local deadline state
	deadline=$(($(date +%s) + $2))
	while :; do
		if ! state=$(k -n "$NS" get job "$1" -o jsonpath='{range .status.conditions[?(@.status=="True")]}{.type} {end}' 2>/dev/null); then
			case $(k -n "$NS" get job "$1" -o name 2>&1 || true) in *NotFound*)
				log "job $1 not found"
				return 1
				;;
			esac
			state= # the API server did not answer; ask again until the deadline
		fi
		case " $state " in
		*" Complete "*) return 0 ;;
		*" Failed "*) break ;;
		esac
		[ "$(date +%s)" -lt "$deadline" ] || {
			log "job $1 did not finish within $2 s"
			break
		}
		sleep 3
	done
	log "job $1 failed: $(k -n "$NS" get job "$1" -o jsonpath='{.status.conditions[?(@.type=="Failed")].message}')"
	k -n "$NS" logs "job/$1" --tail=20 2>&1 | sed 's/^/    /' || true
	return 1
}

# job_nodes NAME: the nodes the Job's pods ran on.
job_nodes() {
	k -n "$NS" get pods -l "job-name=$1" -o jsonpath='{.items[*].spec.nodeName}'
}

primary_pod() {
	k -n "$NS" get cluster ingest-db -o jsonpath='{.status.currentPrimary}'
}

# sql_on POD QUERY: psql as the local superuser inside the pod; times in UTC.
sql_on() {
	k -n "$NS" exec "$1" -c postgres --request-timeout=20s -- \
		env PGOPTIONS=-ctimezone=UTC psql -U postgres -d ingest -v ON_ERROR_STOP=1 -qAt -c "$2"
}
sql() { sql_on "$(primary_pod)" "$1"; }

# raw_objects PREFIX RUN_ID...: runs a Job that counts the .raw objects of each run under
# PREFIX in the bucket through the S3 endpoint; prints "run=count ..." and fails if any
# run has none.
RAW_COUNT_PY='
import os, sys, boto3
from botocore.client import Config
s3 = boto3.client("s3", config=Config(s3={"addressing_style": "path"}))
prefix, runs = sys.argv[1], sys.argv[2:]
n = dict.fromkeys(runs, 0)
pages = s3.get_paginator("list_objects_v2").paginate(Bucket=os.environ["INGEST_RAW_S3_BUCKET"], Prefix=prefix)
for page in pages:
    for obj in page.get("Contents", []):
        name = obj["Key"].rsplit("/", 1)[-1]
        if name.endswith(".raw") and name.split("-")[0] in n:
            n[name.split("-")[0]] += 1
print(" ".join(f"{r}={n[r]}" for r in runs))
sys.exit(0 if all(n.values()) else 1)
'
raw_objects() {
	local name prefix=$1
	name=raw-check-$(date +%s)
	shift
	start_job "$PROBE" "$name" "$SET_COMMAND" "$(json_list python -c "$RAW_COUNT_PY" "$prefix" "$@")" || return 1
	wait_job "$name" 300 >&2 || return 1
	k -n "$NS" logs "job/$name" --tail=1 | grep -E '^[0-9]+=[1-9]'
}

# backfill SOURCE DATASET FROM TO: a one-off Job made from the dataset's CronJob, with
# the arguments `backfill SOURCE DATASET --from FROM --to TO`. Used by `make backfill`.
backfill() {
	local d cj name
	for d in "$3" "$4"; do
		[[ $d =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] || {
			echo "backfill: FROM and TO must be dates as YYYY-MM-DD, got '$d'" >&2
			return 2
		}
	done
	cj=$(k -n "$NS" get cronjobs -l "ingest/source=$1,ingest/dataset=$2" \
		-o jsonpath='{.items[0].metadata.name}' 2>/dev/null) || true
	[ -n "$cj" ] || {
		echo "backfill: no CronJob for $1/$2 in namespace $NS (the command ingest list shows the datasets)" >&2
		return 2
	}
	name=${cj:0:40}-backfill-$(date +%s) # a Job name has at most 63 characters
	log "backfill: job $name from cronjob $cj: backfill $1 $2 --from $3 --to $4"
	start_job "$cj" "$name" "$SET_ARGS" "$(json_list backfill "$1" "$2" --from "$3" --to "$4")" || return 1
	wait_job "$name" 660 || return 1
	k -n "$NS" logs "job/$name" --tail=3
	log "backfill: job $name succeeded"
}

# Quarter-hours of a run's window, and how many of them have no row of the run's dataset.
window_coverage() { # RUN_ID -> "expected|missing"
	sql "with r as (select * from ingest_run where id = $1),
	q as (select generate_series(
		date_bin('15 minutes', r.window_start - interval '1 microsecond', timestamptz '2000-01-01') + interval '15 minutes',
		r.window_end - interval '1 microsecond', interval '15 minutes') as t from r)
	select count(*), count(*) filter (where not exists (
		select 1 from observation o join series s on s.id = o.series_id, r
		where s.source = r.source and s.dataset = r.dataset and o.delivery_start = q.t))
	from q"
}

smoke() {
	local before name line run outcome inserted expected missing raw
	before=$(sql "select coalesce(max(id), 0) from ingest_run")
	need_num "last ingest_run id" "$before"
	name=smoke-probe-$(date +%s)
	log "smoke: job $name from cronjob $PROBE"
	start_job "$PROBE" "$name" || {
		log "smoke: FAIL, cannot create job $name"
		exit 1
	}
	wait_job "$name" 300 || {
		log "smoke: FAIL, the probe job did not succeed"
		exit 1
	}
	# Never `read <<<"$(sql ...)"`: the here-string hides a failed query.
	line=$(sql "select id, outcome, rows_inserted from ingest_run
		where id > $before and source = 'example' and dataset = 'prices' order by id desc limit 1")
	IFS='|' read -r run outcome inserted <<<"$line"
	if [ -z "$run" ] || [ "$outcome" != ok ]; then
		log "smoke: FAIL, no run of example/prices with outcome ok after the job (got '${outcome:-none}')"
		exit 1
	fi
	line=$(window_coverage "$run")
	IFS='|' read -r expected missing <<<"$line"
	need_num "window coverage of run $run" "$expected" "$missing"
	log "smoke: run $run ok on $(job_nodes "$name"), $inserted rows inserted"
	log "smoke: database: $((expected - missing)) of $expected quarter-hours of the run's window have rows"
	if [ "$expected" -eq 0 ] || [ "$missing" -ne 0 ]; then
		log "smoke: FAIL, $missing quarter-hours of run $run's window have no row"
		exit 1
	fi
	raw=$(raw_objects example/prices/ "$run") || {
		log "smoke: FAIL, the bucket holds no raw object of run $run (${raw:-check job failed})"
		exit 1
	}
	log "smoke: bucket: raw objects per run: $raw"
	log "smoke: PASS"
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
	need_kubeconfig smoke.sh "${1:-}"
	smoke
fi
