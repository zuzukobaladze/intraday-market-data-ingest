#!/usr/bin/env bash
# Chaos test: starts a load, stops the kind worker that hosts the database primary while
# that load's transaction is open, checks that a new primary serves and that Jobs still
# write while the worker is down, starts it again and checks that nothing was lost,
# half-loaded or duplicated. Asserts only on the example source's runs it started; one
# Job of an installed source CronJob also runs in the outage, reported but not asserted.
# Exits non-zero on any failed assertion.
#   deploy/scripts/chaos.sh KUBECONFIG
# The only containers it ever stops or starts are ingest-worker, ingest-worker2 and
# ingest-worker3; any other node name is refused before docker is called.
set -euo pipefail

case $BASH_SOURCE in */*) here=${BASH_SOURCE%/*} ;; *) here=. ;; esac
# shellcheck source=smoke.sh
. "$here/smoke.sh"

FAILOVER_LIMIT=120
RECOVERY_LIMIT=300
# The load in flight at the stop: a backfill of this many example days. It stores two raw
# objects per day before its one load transaction, about 35 ms a day in the kind cluster,
# so about 25 s (70k rows, about 130 MiB of its 256Mi), then loads in a few seconds: long
# enough to catch that transaction open. (90 days took 35 s only while Grafana was
# starving the nodes.)
INFLIGHT_DAYS=730
INFLIGHT_LIMIT=300 # seconds for the load to reach its transaction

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
restore() { # never leave the worker stopped, whatever failed or interrupted the script
	if [ -n "$stopped" ]; then
		log "restoring: docker start $stopped"
		docker start "$stopped" >/dev/null || true
	fi
}

# fresh_day [FLOOR]: an example day older than any example row (and than FLOOR), so a
# backfill of it must write rows.
fresh_day() {
	sql "select to_char(least(coalesce(min(o.delivery_start)::date, current_date), '${1:-infinity}'::date) - 1, 'YYYY-MM-DD')
		from observation o join series s on s.id = o.series_id where s.source = 'example'"
}

# The scheduled source Job the test also runs: the first installed CronJob (by name) that
# is not the probe, as "cronjob|source|dataset". Nothing here names a source. Its outcome
# depends on the provider (an outage, a missing secret, a runner it does not answer), so
# it is reported, never asserted.
source_cronjob() {
	k -n "$NS" get cronjobs -o json | jq -r --arg p "$PROBE" 'first(.items[] | select(.metadata.name != $p)
		| [.metadata.name, .metadata.labels["ingest/source"], .metadata.labels["ingest/dataset"]] | join("|"))'
}

# run_jobs TAG: one probe Job (backfill of a fresh example day) and, if a source CronJob
# is installed, one source Job, in parallel; asserts that the probe succeeds and wrote
# rows and raw objects; the source Job's outcome is reported only.
run_jobs() {
	local tag=$1 after day probe src_job=none rows0 rows1 line src_state probe_run outcome ins
	after=$(sql "select coalesce(max(id), 0) from ingest_run")
	rows0=$(sql "select count(*) from observation")
	day=$(fresh_day "$inflight_first")
	need_num "run_jobs counters" "$after" "$rows0"
	probe=chaos-probe-$tag-$(date +%s)
	[ -z "$src_cj" ] || src_job=chaos-source-$tag-$(date +%s)
	log "jobs: $probe (backfill example prices $day), live source job $src_job (from cronjob ${src_cj:-none})"
	start_job "$PROBE" "$probe" "$SET_ARGS" "$(json_list backfill example prices --from "$day" --to "$day")" ||
		fail "cannot create job $probe"
	[ -z "$src_cj" ] || start_job "$src_cj" "$src_job" || log "live source job: cannot create job $src_job (not asserted)"
	wait_job "$probe" 660 || fail "the probe job $probe did not succeed ($tag)"
	log "jobs: $probe ran on: $(job_nodes "$probe")"
	if [ -n "$src_cj" ]; then
		if wait_job "$src_job" 660 >/dev/null 2>&1; then src_state=Complete; else src_state="not Complete"; fi
		line=$(sql "select coalesce(outcome, 'unfinished') from ingest_run where id > $after and source = '$src'
			and dataset = '$src_ds' order by id desc limit 1")
		log "live source job: $src_job outcome=${line:-none} (job $src_state on $(job_nodes "$src_job"); not asserted)"
	fi
	sql "select id, source || '/' || dataset, kind, coalesce(outcome, 'unfinished'), rows_inserted
		from ingest_run where id > $after and (source, dataset) in (('example', 'prices'), ('$src', '$src_ds'))
		order by id" | while IFS='|' read -r id ds kind outcome ins; do
		log "jobs: run $id $ds $kind $outcome rows_inserted=$ins"
	done
	# The probe's own run: its one-day window (the example source's days are Prague days).
	line=$(sql "select id, outcome, rows_inserted from ingest_run where id > $after
		and source = 'example' and kind = 'backfill'
		and window_start = ('$day'::date)::timestamp at time zone 'Europe/Prague'
		and window_end = ('$day'::date + 1)::timestamp at time zone 'Europe/Prague'
		order by id desc limit 1")
	IFS='|' read -r probe_run outcome ins <<<"$line"
	[ "${outcome:-}" = ok ] && [ "${ins:-0}" -gt 0 ] ||
		fail "the probe run wrote no rows ($tag: run=${probe_run:-none} outcome=${outcome:-none} rows_inserted=${ins:-none})"
	rows1=$(sql "select count(*) from observation")
	need_num "observation count" "$rows1"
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

# The rows the given runs wrote (comma-separated ids), as a count and an md5.
run_rows() {
	sql "select count(*) || ' rows, md5 ' || md5(coalesce(string_agg(series_id || '@' || delivery_start || '@' || known_at || '=' || coalesce(value::text, 'null'), ','
		order by series_id, delivery_start, known_at), '')) from observation where run_id = any('{${1}}'::bigint[])"
}

# job_pods NAME: each pod of the Job with its node, phase, exit code and last log line.
job_pods() {
	local pod rest
	k -n "$NS" get pods -l "job-name=$1" -o jsonpath='{range .items[*]}{.metadata.name} {.spec.nodeName} {.status.phase} exit={.status.containerStatuses[0].state.terminated.exitCode}{"\n"}{end}' 2>/dev/null |
		while read -r pod rest; do
			log "  pod $pod $rest: $(k -n "$NS" logs "$pod" --tail=1 2>/dev/null || echo '(no log)')"
		done || true
}

chaos() {
	local primary node rows_before newest periods_before outage_start t_stop now p failover line repeats
	local src_cj src src_ds t_start recovery outage_end runs rows_after failures=0 periods_after
	local after inflight_last inflight_job inflight_run inflight_node inflight_ip inflight_age inflight_phase deadline
	local inflight_pod_case inflight_outcome inflight_state inflight_rows expected missing total distinct
	local outage_ids outage_rows outage_rows_after rerun
	inflight_first=
	trap restore EXIT
	trap 'exit 130' INT TERM # through the EXIT trap, so an interrupt restores the worker too

	log "step 1: record the state (after waiting for every node, the database and the object store)"
	# A previous round's worker may still be bringing its pods back (SeaweedFS, Grafana);
	# while they start, the whole kind cluster can be short of CPU.
	k wait --for=condition=Ready nodes --all --timeout=300s >/dev/null
	k -n "$NS" wait --for=condition=Ready cluster/ingest-db --timeout=300s >/dev/null
	k -n "$NS" wait --for=condition=Ready pod -l app.kubernetes.io/name=seaweedfs --timeout=300s >/dev/null
	# Every long-running pod; Job pods are left out (one that finishes is never Ready again).
	k wait --for=condition=Ready pod -A -l '!job-name' --field-selector=status.phase=Running --timeout=300s >/dev/null
	primary=$(primary_pod)
	node=$(k -n "$NS" get pod "$primary" -o jsonpath='{.spec.nodeName}')
	guard_node "$node"
	line=$(source_cronjob)
	IFS='|' read -r src_cj src src_ds <<<"$line"
	line=$(sql "select count(*), max(known_at) from observation")
	IFS='|' read -r rows_before newest <<<"$line"
	need_num "observation count" "$rows_before"
	periods_before=$(probe_periods "$newest")
	log "rows=$rows_before newest known_at=$newest primary=$primary on $node"
	log "example source before the stop: $periods_before"
	log "pods on $node: $(k -n "$NS" get pods --field-selector "spec.nodeName=$node" -o jsonpath='{.items[*].metadata.name}')"

	log "step 2: start a load, then docker stop $node while its load transaction is open"
	after=$(sql "select coalesce(max(id), 0) from ingest_run")
	need_num "last ingest_run id" "$after"
	inflight_last=$(fresh_day)
	inflight_first=$(sql "select to_char('$inflight_last'::date - $((INFLIGHT_DAYS - 1)), 'YYYY-MM-DD')")
	inflight_job=chaos-inflight-$(date +%s)
	log "load: $inflight_job (backfill example prices $inflight_first to $inflight_last, $INFLIGHT_DAYS days)"
	start_job "$PROBE" "$inflight_job" "$SET_ARGS" \
		"$(json_list backfill example prices --from "$inflight_first" --to "$inflight_last")" ||
		fail "cannot create job $inflight_job"
	# In flight: its pod runs and its run has started (an ingest_run row, no outcome yet).
	deadline=$(($(date +%s) + 120))
	until inflight_run=$(sql "select id from ingest_run where id > $after and source = 'example'
		and kind = 'backfill' and outcome is null order by id limit 1") && [ -n "$inflight_run" ] &&
		[ "$(k -n "$NS" get pods -l "job-name=$inflight_job" -o jsonpath='{.items[*].status.phase}')" = Running ]; do
		[ "$(date +%s)" -lt "$deadline" ] || fail "the load did not start within 120 s"
		sleep 1
	done
	line=$(k -n "$NS" get pods -l "job-name=$inflight_job" -o jsonpath='{.items[0].spec.nodeName}|{.items[0].status.podIP}')
	IFS='|' read -r inflight_node inflight_ip <<<"$line"
	# Its phase, from its own backend on the primary, polled without pause: the load
	# transaction holds the dataset's advisory lock; before it, the run fetches and stores
	# raw payloads and parses them. The stop follows the first poll that sees the lock.
	deadline=$(($(date +%s) + INFLIGHT_LIMIT))
	while :; do
		line=$(sql_on "$primary" "select extract(epoch from now() - started_at)::int, (select case
			when bool_or(l.locktype = 'advisory' and l.granted) then 'loading (its load transaction open), connected to the primary'
			when count(a.pid) > 0 then 'fetching and storing raw payloads, connected to the primary'
			else 'no connection on the primary' end
			from pg_stat_activity a left join pg_locks l on l.pid = a.pid where a.client_addr = '${inflight_ip:-0.0.0.0}'::inet), now()
			from ingest_run where id = $inflight_run and outcome is null") ||
			fail "could not read the phase of run $inflight_run on $primary; nothing stopped"
		IFS='|' read -r inflight_age inflight_phase outage_start <<<"$line"
		[ -n "$outage_start" ] || fail "run $inflight_run finished before its load transaction was seen open; nothing stopped"
		case $inflight_phase in loading*) break ;; esac
		[ "$(date +%s)" -lt "$deadline" ] ||
			fail "run $inflight_run did not open its load transaction within $INFLIGHT_LIMIT s (last phase: $inflight_phase)"
	done
	stopped=$node # before the stop: an interrupted or failed stop still restores it
	log "docker stop $node"
	t_stop=$(date +%s)
	docker stop "$node" >/dev/null
	log "stopped $node; load in flight: run $inflight_run, started $inflight_age s before the stop," \
		"phase $inflight_phase, pod on $inflight_node"
	if [ "$inflight_node" = "$node" ]; then
		inflight_pod_case="its pod died with the node"
	else
		inflight_pod_case="its pod survived on $inflight_node and lost its database connection"
	fi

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
	job_pods "$inflight_job"

	log "step 4: jobs while $node is down"
	run_jobs outage
	# What the outage wrote, to compare after the old primary has rejoined.
	outage_ids=$(sql "select coalesce(string_agg(id::text, ',' order by id), '') from ingest_run
		where finished_at >= '$outage_start' and outcome in ('ok', 'empty')")
	outage_rows=$(run_rows "$outage_ids")
	log "rows written during the outage (runs ${outage_ids:-none}): $outage_rows"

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

	log "step 6: jobs again, the in-flight load's window again, then the checks"
	run_jobs after
	# The in-flight Job: its retry may have reloaded the window; a pod left on the stopped
	# node or a connection to the dead primary may also keep it running until its deadline.
	# It may also end Failed: its two retries can run out before failover ends (a known
	# limit; scheduled runs heal through their lookback, a manual backfill is re-run, as
	# the later run below does). Not asserted either way; the window must be complete.
	if wait_job "$inflight_job" 120 >/dev/null; then inflight_state="Complete"; else
		inflight_state=$(k -n "$NS" get job "$inflight_job" \
			-o jsonpath='{.status.conditions[?(@.status=="True")].type}|{.status.active}' 2>/dev/null || echo unknown)
		case $inflight_state in
		*Failed*) inflight_state="Failed ($inflight_state)" ;;
		*"|"[1-9]*) inflight_state="still active after 120 s ($inflight_state)" ;;
		*) inflight_state="state unknown ($inflight_state)" ;;
		esac
	fi
	log "load job $inflight_job: $inflight_state"
	job_pods "$inflight_job"
	# The later run below covers its window; a still-running attempt must not race it.
	k -n "$NS" delete job "$inflight_job" --wait=false >/dev/null 2>&1 || true
	rerun=chaos-rerun-$(date +%s)
	log "jobs: $rerun (backfill example prices $inflight_first to $inflight_last, the in-flight window)"
	start_job "$PROBE" "$rerun" "$SET_ARGS" \
		"$(json_list backfill example prices --from "$inflight_first" --to "$inflight_last")" ||
		fail "cannot create job $rerun"
	wait_job "$rerun" 660 || fail "the later run over the in-flight window did not succeed"
	log "jobs: $rerun ran on: $(job_nodes "$rerun")"
	sql "select id, kind, coalesce(outcome, 'unfinished'), rows_inserted, replace(coalesce(error, ''), E'\n', ' ')
		from ingest_run where id >= $inflight_run and source = 'example'
		and window_start = (select window_start from ingest_run where id = $inflight_run)
		and window_end = (select window_end from ingest_run where id = $inflight_run) order by id" |
		while IFS='|' read -r id kind outcome ins err; do
			log "load window: run $id $kind $outcome rows_inserted=${ins:-} ${err:+error=$err}"
		done

	line=$(sql "select coalesce(outcome, 'unfinished'), coalesce(finished_at > '$outage_start', true),
		(select count(*) from observation where run_id = $inflight_run) from ingest_run where id = $inflight_run")
	IFS='|' read -r inflight_outcome line inflight_rows <<<"$line"
	need_num "rows of run $inflight_run" "$inflight_rows"
	if [ "$line" = t ]; then log "check: run $inflight_run was in flight at the stop (outcome now: $inflight_outcome)"; else
		log "FAIL: run $inflight_run finished before the stop; no load was in flight"
		failures=$((failures + 1))
	fi
	if [ "$inflight_outcome" = ok ] || [ "$inflight_rows" -eq 0 ]; then
		log "check: nothing half-loaded: run $inflight_run ($inflight_outcome) has $inflight_rows rows"
	else
		log "FAIL: run $inflight_run ended $inflight_outcome but $inflight_rows rows carry its run_id"
		failures=$((failures + 1))
	fi
	line=$(window_coverage "$inflight_run")
	IFS='|' read -r expected missing <<<"$line"
	line=$(sql "select count(*), count(distinct (o.series_id, o.delivery_start)) from observation o
		join series s on s.id = o.series_id, ingest_run r where r.id = $inflight_run and s.source = r.source
		and s.dataset = r.dataset and o.delivery_start >= r.window_start and o.delivery_start < r.window_end")
	IFS='|' read -r total distinct <<<"$line"
	need_num "in-flight window counts" "$expected" "$missing" "$total" "$distinct"
	if [ "$expected" -gt 0 ] && [ "$missing" -eq 0 ] && [ "$total" -eq "$distinct" ]; then
		log "check: the in-flight window is complete: $distinct of $expected quarter-hours, each loaded once"
	else
		log "FAIL: in-flight window: $missing of $expected quarter-hours missing, $total rows for $distinct periods"
		failures=$((failures + 1))
	fi

	# The primary key already rules out a literal duplicate (series_id, delivery_start,
	# known_at). This checks what a retry could get wrong: in every window chaos loaded,
	# a period's value is stored again, under a later known_at, only if it changed.
	repeats=$(sql "select count(*) from (select o.value, lag(o.value) over w as prev, row_number() over w as n
		from observation o join series s on s.id = o.series_id
		where s.source = 'example' and exists (select 1 from ingest_run r where r.id > $after and r.source = 'example'
			and o.delivery_start >= r.window_start and o.delivery_start < r.window_end)
		window w as (partition by o.series_id, o.delivery_start order by o.known_at)) v
		where n > 1 and value is not distinct from prev")
	need_num "repeated values" "$repeats"
	if [ "$repeats" -eq 0 ]; then log "check: in the windows chaos loaded, no unchanged value was stored twice"; else
		log "FAIL: in the windows chaos loaded, $repeats values were stored again unchanged under a later known_at"
		failures=$((failures + 1))
	fi
	periods_after=$(probe_periods "$newest")
	if [ "$periods_after" = "$periods_before" ]; then
		log "check: every example period from before the stop is present ($periods_after)"
	else
		log "FAIL: example periods from before the stop changed: before $periods_before, now $periods_after"
		failures=$((failures + 1))
	fi
	outage_rows_after=$(run_rows "$outage_ids")
	if [ "$outage_rows_after" = "$outage_rows" ]; then
		log "check: the rows written during the outage are all still there ($outage_rows_after)"
	else
		log "FAIL: rows written during the outage changed: then $outage_rows, now $outage_rows_after"
		failures=$((failures + 1))
	fi
	line=$(sql "select string_agg(source || '/' || dataset || '=' || outcome, ' ' order by source, dataset)
		from (select distinct on (source, dataset) source, dataset, outcome from ingest_run
		where finished_at is not null order by source, dataset, id desc) l")
	log "latest finished run per dataset (information): $line"
	line=$(sql "select coalesce((select outcome from ingest_run where id > $after and source = 'example'
		and finished_at is not null order by id desc limit 1), 'none')")
	case $line in ok | empty) log "check: the latest finished example run chaos started is $line" ;; *)
		log "FAIL: the latest finished example run chaos started ended '$line'"
		failures=$((failures + 1))
		;;
	esac

	log "ingest_run rows started during the outage ($outage_start to $outage_end), and the in-flight run:"
	sql "select id, source || '/' || dataset, kind, coalesce(outcome, 'unfinished'), started_at, rows_inserted,
		replace(coalesce(error, ''), E'\n', ' ') from ingest_run
		where (started_at >= '$outage_start' and started_at < '$outage_end') or id = $inflight_run order by id" |
		while IFS='|' read -r id ds kind outcome started ins err; do
			log "  run $id $ds $kind $outcome started=$started rows_inserted=${ins:-} ${err:+error=$err}"
		done
	runs=$(sql "select count(*) || ' (' || count(*) filter (where outcome in ('ok', 'empty')) || ' ok or empty, '
		|| count(*) filter (where outcome = 'failed') || ' failed, ' || count(*) filter (where outcome is null) || ' unfinished)'
		from ingest_run where started_at >= '$outage_start' and started_at < '$outage_end'")
	rows_after=$(sql "select count(*) from observation")

	log "step 7: summary"
	echo "node stopped:            $node (hosted primary $primary; started again, healthy after $recovery s)"
	echo "load in flight at stop:  yes, run $inflight_run ($inflight_age s old, phase $inflight_phase; $inflight_pod_case); final outcome $inflight_outcome, $inflight_rows rows"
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
