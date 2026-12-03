"""smoke.sh, chaos.sh and `make backfill`: the checks that run before any cluster call,
against stub kubectl and docker on an isolated PATH."""

import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.deploy

ROOT = Path(__file__).parents[2]
SCRIPTS = ROOT / "deploy" / "scripts"
BASH = shutil.which("bash") or "bash"
# What `kubectl create job --from ... --dry-run=client -o json` gives start_job to edit.
JOB = '{"spec": {"template": {"spec": {"containers": [{}]}}}}'


LOADING = "3|loading (its load transaction open), connected to the primary|2026-12-03"


def stubs(
    tmp_path: Path,
    node: str,
    docker_status: int = 1,
    inflight: str | None = LOADING,
) -> dict[str, str]:
    """kubectl answers `node` to a nodeName query, one source CronJob to a list of all,
    no CronJob to a label query, `inflight` to the in-flight phase poll (a failed call
    when None), and 1 to anything else; docker logs its arguments and exits with
    `docker_status`."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    cronjobs = (
        '{"items": [{"metadata": {"name": "src-ds", '
        '"labels": {"ingest/source": "src", "ingest/dataset": "ds"}}}]}'
    )
    poll = "exit 1" if inflight is None else f"printf '%s' '{inflight}'"
    (bin_dir / "kubectl").write_text(
        f"#!/bin/sh\ncase \"$*\" in *nodeName*) printf '%s' '{node}' ;; "
        f"*'get cronjobs -o json'*) printf '%s' '{cronjobs}' ;; "
        f"*dry-run*) printf '%s' '{JOB}' ;; *'create -f -'*) cat >/dev/null ;; "
        "*cronjobs*) ;; *status.phase*) printf Running ;; "
        f"*pg_stat_activity*) {poll} ;; *) printf 1 ;; esac\n"
    )
    (bin_dir / "docker").write_text(
        f'#!/bin/sh\necho "$*" >> {tmp_path}/docker.log\nexit {docker_status}\n'
    )
    for f in bin_dir.iterdir():
        f.chmod(0o755)
    kc = tmp_path / "kubeconfig"
    kc.write_text("")
    return {"PATH": f"{bin_dir}:/usr/bin:/bin", "KC": str(kc)}


def run(cmd: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd, env=env, capture_output=True, text=True, check=False, cwd=ROOT
    )


@pytest.mark.parametrize("script", ["smoke.sh", "chaos.sh"])
def test_needs_an_existing_kubeconfig(tmp_path: Path, script: str) -> None:
    env = stubs(tmp_path, "ingest-worker")
    r = run([BASH, str(SCRIPTS / script)], env)
    assert r.returncode == 2
    assert f"usage: {script} KUBECONFIG" in r.stderr
    r = run([BASH, str(SCRIPTS / script), str(tmp_path / "missing")], env)
    assert r.returncode == 2
    assert "not found" in r.stderr
    assert not (tmp_path / "docker.log").exists()


@pytest.mark.parametrize(
    "node",
    [
        "",
        "ingest-control-plane",
        "ingest-worker4",
        "ingest-worker2 ",
        "ingest-dev-db",
        "kind-worker",
        "ingest-worker; true",
    ],
)
def test_chaos_refuses_any_other_node_before_docker(tmp_path: Path, node: str) -> None:
    env = stubs(tmp_path, node)
    r = run([BASH, str(SCRIPTS / "chaos.sh"), env["KC"]], env)
    assert r.returncode == 2, r.stdout + r.stderr
    assert f"refusing to stop node '{node}'" in r.stderr
    assert not (tmp_path / "docker.log").exists()


@pytest.mark.parametrize("node", ["ingest-worker", "ingest-worker2", "ingest-worker3"])
def test_chaos_stops_a_project_worker(tmp_path: Path, node: str) -> None:
    env = stubs(tmp_path, node)
    r = run([BASH, str(SCRIPTS / "chaos.sh"), env["KC"]], env)
    # The stub docker fails, so the script stops right after calling it, and still
    # starts the worker again: a failed stop may have stopped it.
    assert r.returncode != 0
    assert (tmp_path / "docker.log").read_text() == f"stop {node}\nstart {node}\n"


def test_chaos_stops_nothing_when_the_load_finishes_before_its_transaction_is_seen(
    tmp_path: Path,
) -> None:
    """The node is stopped only while the in-flight run holds its load lock."""
    env = stubs(tmp_path, "ingest-worker", inflight="")
    r = run([BASH, str(SCRIPTS / "chaos.sh"), env["KC"]], env)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "before its load transaction was seen open" in r.stdout
    assert not (tmp_path / "docker.log").exists()


def test_chaos_ends_the_round_with_a_message_when_the_phase_poll_fails(
    tmp_path: Path,
) -> None:
    env = stubs(tmp_path, "ingest-worker", inflight=None)
    r = run([BASH, str(SCRIPTS / "chaos.sh"), env["KC"]], env)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "FAIL: " in r.stdout and "phase" in r.stdout
    assert not (tmp_path / "docker.log").exists()


def test_chaos_restores_the_worker_when_a_later_step_is_interrupted(
    tmp_path: Path,
) -> None:
    env = stubs(tmp_path, "ingest-worker3", docker_status=0)
    log = tmp_path / "docker.log"
    proc = subprocess.Popen(
        [BASH, str(SCRIPTS / "chaos.sh"), env["KC"]],
        env=env,
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    deadline = time.monotonic() + 30
    while not (log.exists() and "stop" in log.read_text()):
        assert proc.poll() is None and time.monotonic() < deadline, proc.communicate()
        time.sleep(0.2)
    # Step 3 now polls for a new primary that the stub never reports.
    proc.send_signal(signal.SIGTERM)
    out, err = proc.communicate(timeout=30)
    assert proc.returncode != 0
    assert log.read_text() == "stop ingest-worker3\nstart ingest-worker3\n", out + err


def smoke_stub(tmp_path: Path, coverage: str) -> dict[str, str]:
    """kubectl for a smoke run whose job completes, whose run and raw objects are found,
    and whose window-coverage query runs `coverage` (shell)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "kubectl").write_text(
        '#!/bin/sh\ncase "$*" in '
        f"*dry-run*) printf '%s' '{JOB}' ;; *'create -f -'*) cat >/dev/null ;; "
        f"*generate_series*) {coverage} ;; "
        "*conditions*) printf 'Complete ' ;; "
        "*'order by id desc limit 1'*) printf '5|ok|0' ;; "
        "*logs*) echo 5=3 ;; *) printf 1 ;; esac\n"
    )
    (bin_dir / "kubectl").chmod(0o755)
    kc = tmp_path / "kubeconfig"
    kc.write_text("")
    return {"PATH": f"{bin_dir}:/usr/bin:/bin", "KC": str(kc)}


@pytest.mark.parametrize(
    "coverage",
    ["echo 'psql: error' >&2; exit 1", "true", "printf '|'", "printf '96|x'"],
    ids=["query-fails", "no-output", "empty-fields", "not-a-number"],
)
def test_smoke_fails_when_its_coverage_query_fails(
    tmp_path: Path, coverage: str
) -> None:
    env = smoke_stub(tmp_path, coverage)
    r = run([BASH, str(SCRIPTS / "smoke.sh"), env["KC"]], env)
    assert r.returncode != 0, r.stdout + r.stderr
    assert "PASS" not in r.stdout


def test_smoke_passes_with_a_complete_window(tmp_path: Path) -> None:
    env = smoke_stub(tmp_path, "printf '192|0'")
    r = run([BASH, str(SCRIPTS / "smoke.sh"), env["KC"]], env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "smoke: PASS" in r.stdout


def backfill(tmp_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = stubs(tmp_path, "")
    script = f'. {SCRIPTS}/smoke.sh && kc=$0 && backfill "$@"'
    return run([BASH, "-c", script, env["KC"], *args], env)


def test_backfill_needs_iso_dates(tmp_path: Path) -> None:
    r = backfill(tmp_path, "ote", "dayahead_prices", "2026-11-1", "2026-11-08")
    assert r.returncode == 2
    assert "YYYY-MM-DD, got '2026-11-1'" in r.stderr


def test_backfill_needs_the_dataset_cronjob(tmp_path: Path) -> None:
    r = backfill(tmp_path, "ote", "nope", "2026-11-02", "2026-11-08")
    assert r.returncode == 2
    assert "no CronJob for ote/nope" in r.stderr


def test_make_backfill_names_missing_variables() -> None:
    make = shutil.which("make") or "make"
    r = subprocess.run(
        [make, "-s", "backfill", "SOURCE=ote", "DATASET=dayahead_prices"],
        capture_output=True,
        text=True,
        check=False,
        cwd=ROOT,
    )
    assert r.returncode == 2
    assert "usage: make backfill SOURCE=" in r.stderr


def helper(
    tmp_path: Path, kubectl: str, script: str
) -> subprocess.CompletedProcess[str]:
    """Runs `script` with smoke.sh's helpers sourced, `kubectl` as the stub's body."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "kubectl").write_text(f"#!/bin/sh\n{kubectl}\n")
    (bin_dir / "kubectl").chmod(0o755)
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin"}
    return run([BASH, "-c", f". {SCRIPTS}/smoke.sh && kc=x && {script}"], env)


def test_start_job_drops_the_cronjob_owner(tmp_path: Path) -> None:
    job = (
        '{"metadata": {"name": "j", "ownerReferences": [{"kind": "CronJob"}]}, '
        '"spec": {}}'
    )
    r = helper(
        tmp_path,
        f"case \"$*\" in *dry-run*) printf '%s' '{job}' ;; "
        f"*'create -f -'*) cat > {tmp_path}/created.json ;; esac",
        "start_job cj j",
    )
    assert r.returncode == 0, r.stderr
    created = (tmp_path / "created.json").read_text()
    assert '"name": "j"' in created and "ownerReferences" not in created


def test_wait_job_stops_when_the_job_is_gone(tmp_path: Path) -> None:
    r = helper(
        tmp_path,
        "echo 'Error from server (NotFound): jobs.batch \"j\" not found' >&2; exit 1",
        "wait_job j 60",
    )
    assert r.returncode == 1
    assert "job j not found" in r.stdout


def test_wait_job_rides_out_an_api_server_that_does_not_answer(tmp_path: Path) -> None:
    # The first two status reads fail (TLS handshake timeout), the third says Complete.
    n = tmp_path / "n"
    r = helper(
        tmp_path,
        f"echo x >> {n}; [ $(wc -l < {n}) -gt 3 ] && printf 'Complete ' && exit 0; "
        "echo 'Unable to connect to the server: TLS handshake timeout' >&2; exit 1",
        "wait_job j 60",
    )
    assert r.returncode == 0, r.stdout + r.stderr
