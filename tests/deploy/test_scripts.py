"""smoke.sh, chaos.sh and `make backfill`: the checks that run before any cluster call,
against stub kubectl and docker on an isolated PATH."""

import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.deploy

ROOT = Path(__file__).parents[2]
SCRIPTS = ROOT / "deploy" / "scripts"
BASH = shutil.which("bash") or "bash"


def stubs(tmp_path: Path, node: str) -> dict[str, str]:
    """kubectl answers `node` to a nodeName query, one source CronJob to a list of all,
    no CronJob to a label query, and 1 to anything else; docker logs its arguments
    and fails."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    cronjobs = (
        '{"items": [{"metadata": {"name": "src-ds", '
        '"labels": {"ingest/source": "src", "ingest/dataset": "ds"}}}]}'
    )
    (bin_dir / "kubectl").write_text(
        f"#!/bin/sh\ncase \"$*\" in *nodeName*) printf '%s' '{node}' ;; "
        f"*'get cronjobs -o json'*) printf '%s' '{cronjobs}' ;; "
        "*cronjobs*) ;; *) printf 1 ;; esac\n"
    )
    (bin_dir / "docker").write_text(
        f'#!/bin/sh\necho "$*" >> {tmp_path}/docker.log\nexit 1\n'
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
    # The stub docker fails, so the script stops right after calling it.
    assert r.returncode != 0
    assert (tmp_path / "docker.log").read_text() == f"stop {node}\n"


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
