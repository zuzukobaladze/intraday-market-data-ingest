#!/usr/bin/env bash
# Chaos test: stops the kind worker that hosts the database primary, checks that a new
# primary serves and that Jobs still write while it is down, starts it again and checks
# that nothing was lost or duplicated. Exits non-zero on any failed assertion.
#   deploy/scripts/chaos.sh KUBECONFIG
# The only containers it ever stops or starts are ingest-worker, ingest-worker2 and
# ingest-worker3; any other node name is refused before docker is called.
set -euo pipefail

case $BASH_SOURCE in */*) here=${BASH_SOURCE%/*} ;; *) here=. ;; esac
# shellcheck source=smoke.sh
. "$here/smoke.sh"

FAILOVER_LIMIT=120
RECOVERY_LIMIT=300

guard_node() {
	case $1 in
	ingest-worker | ingest-worker2 | ingest-worker3) ;;
	*)
		echo "chaos: refusing to stop node '$1': only ingest-worker, ingest-worker2 or ingest-worker3" >&2
		exit 2
		;;
	esac
}

fail() {
	log "FAIL: $*"
	exit 1
}

stopped=
restore() { # never leave the worker stopped, whatever failed
	if [ -n "$stopped" ]; then
		log "restoring: docker start $stopped"
		docker start "$stopped" >/dev/null || true
	fi
}

# The example day the probe backfills: one day older than any example row, so its rows
# are new and the run must write them.
FRESH_DAY_SQL="select to_char(coalesce(min(o.delivery_start), now())::date - 1, 'YYYY-MM-DD')
	from observation o join series s on s.id = o.series_id where s.source = 'example'"

# The scheduled source Job the test runs: the first installed CronJob (by name) that is
# not the probe, as "cronjob|source|dataset". Nothing here names a source.
source_cronjob() {
	k -n "$NS" get cronjobs -o json | jq -r --arg p "$PROBE" 'first(.items[] | select(.metadata.name != $p)
		| [.metadata.name, .metadata.labels["ingest/source"], .metadata.labels["ingest/dataset"]] | join("|"))'
}

# run_jobs TAG: one probe Job (backfill of a fresh example day) and one source Job, in
# parallel; asserts both succeed and that the probe wrote rows and raw objects.
run_jobs() {
	local tag=$1 after day probe src_job rows0 rows1 line ok=1 probe_run outcome ins
	after=$(sql "select coalesce(max(id), 0) from ingest_run")
	rows0=$(sql "select count(*) from observation")
	day=$(sql "$FRESH_DAY_SQL")
	probe=chaos-probe-$tag-$(date +%s)
	src_job=chaos-source-$tag-$(date +%s)
	log "jobs: $probe (backfill example prices $day), $src_job (from cronjob $src_cj)"
	start_job "$PROBE" "$probe" "$SET_ARGS" "$(json_list backfill example prices --from "$day" --to "$day")"
	start_job "$src_cj" "$src_job"
	wait_job "$probe" 660 || ok=
	wait_job "$src_job" 660 || ok=
	log "jobs: $probe ran on: $(job_nodes "$probe"); $src_job ran on: $(job_nodes "$src_job")"
	[ -n "$ok" ] || fail "a job did not succeed ($tag)"
	sql "select id, source || '/' || dataset, kind, coalesce(outcome, 'unfinished'), rows_inserted
		from ingest_run where id > $after and (source, dataset) in (('example', 'prices'), ('$src', '$src_ds'))
		order by id" | while IFS='|' read -r id ds kind outcome ins; do
		log "jobs: run $id $ds $kind $outcome rows_inserted=$ins"
	done
	line=$(sql "select r.id, r.outcome, r.rows_inserted from ingest_run r where r.id > $after
		and r.source = 'example' and r.kind = 'backfill' order by r.id desc limit 1")
	IFS='|' read -r probe_run outcome ins <<<"$line"
	[ "${outcome:-}" = ok ] && [ "${ins:-0}" -gt 0 ] ||
		fail "the probe run wrote no rows ($tag: run=${probe_run:-none} outcome=${outcome:-none} rows_inserted=${ins:-none})"
	line=$(sql "select outcome from ingest_run where id > $after and source = '$src'
		and dataset = '$src_ds' order by id desc limit 1")
	case $line in ok | empty) ;; *) fail "the $src/$src_ds run ended '${line:-none}' ($tag)" ;; esac
	rows1=$(sql "select count(*) from observation")
	[ "$rows1" -gt "$rows0" ] || fail "observation rows did not grow ($tag: $rows0 -> $rows1)"
	log "jobs: observation rows $rows0 -> $rows1"
	line=$(raw_objects example/prices/ "$probe_run") ||
		fail "the bucket holds no raw object of probe run $probe_run ($tag)"
	log "jobs: bucket holds the probe run's raw objects: $line"
}

# Distinct (series, delivery period) of the example source known at or before $1.
probe_periods() {
	sql "select count(*) || ' periods, md5 ' || md5(coalesce(string_agg(series_id || '@' || delivery_start, ',' order by series_id, delivery_start), ''))
		from (select distinct o.series_id, o.delivery_start from observation o join series s on s.id = o.series_id
		where s.source = 'example' and o.known_at <= '$1') p"
}

chaos() {
	local primary node rows_before newest periods_before outage_start t_stop now p failover
	local src_cj src src_ds t_start recovery outage_end runs rows_after failures=0 line periods_after
	trap restore EXIT

	log "step 1: record the state (after waiting for every node, the database and the object store)"
	# A previous round's worker may still be bringing its SeaweedFS pods back.
	k wait --for=condition=Ready nodes --all --timeout=300s >/dev/null
	k -n "$NS" wait --for=condition=Ready cluster/ingest-db --timeout=300s >/dev/null
	k -n "$NS" wait --for=condition=Ready pod -l app.kubernetes.io/name=seaweedfs --timeout=300s >/dev/null
	primary=$(primary_pod)
	node=$(k -n "$NS" get pod "$primary" -o jsonpath='{.spec.nodeName}')
	guard_node "$node"
	IFS='|' read -r src_cj src src_ds <<<"$(source_cronjob)"
	[ -n "$src_ds" ] || fail "no source CronJob besides $PROBE in namespace $NS"
	IFS='|' read -r rows_before newest <<<"$(sql "select count(*), max(known_at) from observation")"
	periods_before=$(probe_periods "$newest")
	log "rows=$rows_before newest known_at=$newest primary=$primary on $node"
	log "example source before the stop: $periods_before"
	log "pods on $node: $(k -n "$NS" get pods --field-selector "spec.nodeName=$node" -o jsonpath='{.items[*].metadata.name}')"

	log "step 2: docker stop $node"
	outage_start=$(sql "select now()")
	t_stop=$(date +%s)
	docker stop "$node" >/dev/null
	stopped=$node

	# Serving: promoted, and the only ready endpoint of ingest-db-rw, the Service the Jobs use.
	log "step 3: wait for a new primary that serves (limit ${FAILOVER_LIMIT} s)"
	while :; do
		now=$(date +%s)
		p=$(primary_pod 2>/dev/null || true)
		if [ -n "$p" ] && [ "$p" != "$primary" ] &&
			[ "$(k -n "$NS" get endpointslices -l kubernetes.io/service-name=ingest-db-rw \
				-o jsonpath='{.items[*].endpoints[?(@.conditions.ready==true)].targetRef.name}' 2>/dev/null || true)" = "$p" ] &&
			[ "$(sql_on "$p" "select pg_is_in_recovery()" 2>/dev/null || true)" = f ]; then
			break
		fi
		[ $((now - t_stop)) -lt "$FAILOVER_LIMIT" ] ||
			fail "no new primary serving within ${FAILOVER_LIMIT} s (currentPrimary=${p:-unknown})"
		sleep 2
	done
	failover=$((now - t_stop))
	log "new primary $p serving after $failover s"
	# Pods created before the node is marked NotReady may be scheduled onto it and hang.
	until [ "$(k get node "$node" -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}')" != True ]; do
		[ $(($(date +%s) - t_stop)) -lt 180 ] || fail "node $node still Ready 180 s after the stop"
		sleep 2
	done
	log "node $node is NotReady"

	log "step 4: jobs while $node is down"
	run_jobs outage

	log "step 5: docker start $node; wait for three healthy instances (limit ${RECOVERY_LIMIT} s)"
	t_start=$(date +%s)
	docker start "$node" >/dev/null
	stopped=
	while :; do
		now=$(date +%s)
		line=$(k -n "$NS" get cluster ingest-db -o jsonpath='{.status.readyInstances}|{.status.phase}' 2>/dev/null || true)
		[ "$line" = "3|Cluster in healthy state" ] && break
		[ $((now - t_start)) -lt "$RECOVERY_LIMIT" ] ||
			fail "database not healthy ${RECOVERY_LIMIT} s after the start (readyInstances|phase: $line)"
		sleep 3
	done
	recovery=$((now - t_start))
	outage_end=$(sql "select now()")
	log "three instances healthy after $recovery s (primary $(primary_pod))"

	log "step 6: jobs again, then the checks"
	run_jobs after

	line=$(sql "select count(*) from (select 1 from observation group by series_id, delivery_start, known_at having count(*) > 1) d")
	if [ "$line" -eq 0 ]; then log "check: no duplicate (series_id, delivery_start, known_at)"; else
		log "FAIL: $line duplicate (series_id, delivery_start, known_at) keys"
		failures=$((failures + 1))
	fi
	periods_after=$(probe_periods "$newest")
	if [ "$periods_after" = "$periods_before" ]; then
		log "check: every example period from before the stop is present ($periods_after)"
	else
		log "FAIL: example periods from before the stop changed: before $periods_before, now $periods_after"
		failures=$((failures + 1))
	fi
	line=$(sql "select string_agg(source || '/' || dataset || '=' || outcome, ' ' order by source, dataset)
		from (select distinct on (source, dataset) source, dataset, outcome from ingest_run
		where finished_at is not null order by source, dataset, id desc) l")
	log "check: latest finished run per dataset: $line"
	case " $line" in *=failed*)
		log "FAIL: a dataset's latest run failed"
		failures=$((failures + 1))
		;;
	esac

	log "ingest_run rows started during the outage ($outage_start to $outage_end):"
	sql "select id, source || '/' || dataset, kind, coalesce(outcome, 'unfinished'), started_at, rows_inserted, replace(coalesce(error, ''), E'\n', ' ')
		from ingest_run where started_at >= '$outage_start' and started_at < '$outage_end' order by id" |
		while IFS='|' read -r id ds kind outcome started ins err; do
			log "  run $id $ds $kind $outcome started=$started rows_inserted=${ins:-} ${err:+error=$err}"
		done
	runs=$(sql "select count(*) || ' (' || count(*) filter (where outcome in ('ok', 'empty')) || ' ok or empty, '
		|| count(*) filter (where outcome = 'failed') || ' failed, ' || count(*) filter (where outcome is null) || ' unfinished)'
		from ingest_run where started_at >= '$outage_start' and started_at < '$outage_end'")
	rows_after=$(sql "select count(*) from observation")

	log "step 7: summary"
	echo "node stopped:            $node (hosted primary $primary; started again, healthy after $recovery s)"
	echo "failover:                $failover s to serving primary $p (limit $FAILOVER_LIMIT s)"
	echo "runs during the outage:  $runs"
	echo "rows before and after:   $rows_before -> $rows_after"
	if [ "$failures" -eq 0 ]; then
		echo "verdict:                 PASS"
	else
		echo "verdict:                 FAIL ($failures failed checks)"
		exit 1
	fi
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
	need_kubeconfig chaos.sh "${1:-}"
	chaos
fi
