"""deploy/scripts/preflight.sh, run against stub tools on an isolated PATH."""

import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[2] / "deploy" / "scripts" / "preflight.sh"
GIB = 1024**3
TOOLS = ("docker", "kind", "kubectl", "helm", "terraform")


def stub(bin_dir: Path, name: str, output: str = "") -> None:
    path = bin_dir / name
    path.write_text(f"#!/bin/sh\nprintf '%s' '{output}'\n")
    path.chmod(0o755)


def run(
    tmp_path: Path,
    *,
    missing: tuple[str, ...] = (),
    memory: int = 8 * GIB,
    clusters: str = "",
    state: str | None = None,
) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    grep = shutil.which("grep")
    assert grep
    (bin_dir / "grep").symlink_to(grep)
    for tool in TOOLS:
        if tool not in missing:
            stub(bin_dir, tool, {"docker": str(memory), "kind": clusters}.get(tool, ""))
    state_file = tmp_path / "terraform.tfstate"
    if state is not None:
        state_file.write_text(state)
    bash = shutil.which("bash")
    assert bash
    return subprocess.run(
        [bash, str(SCRIPT)],
        env={"PATH": str(bin_dir), "CLUSTER_STATE": str(state_file)},
        capture_output=True,
        text=True,
        check=False,
    )


def test_passes_when_everything_is_in_place(tmp_path: Path) -> None:
    r = run(tmp_path)
    assert r.returncode == 0, r.stderr
    assert r.stderr == ""


@pytest.mark.parametrize("tool", TOOLS)
def test_reports_a_missing_tool(tmp_path: Path, tool: str) -> None:
    r = run(tmp_path, missing=(tool,))
    assert r.returncode == 1
    assert f"missing tool: {tool}" in r.stderr


def test_reports_each_problem_on_its_own_line(tmp_path: Path) -> None:
    r = run(tmp_path, missing=("kind", "helm"), memory=4 * GIB)
    assert r.returncode == 1
    lines = r.stderr.splitlines()
    assert len(lines) == 3, lines
    assert "4096 MiB" in r.stderr


def test_reports_docker_memory_under_7_gib(tmp_path: Path) -> None:
    r = run(tmp_path, memory=7 * GIB - 1)
    assert r.returncode == 1
    assert "at least 7 GiB" in r.stderr


def test_reports_a_cluster_terraform_does_not_know(tmp_path: Path) -> None:
    r = run(tmp_path, clusters="other\ningest")
    assert r.returncode == 1
    assert "kind cluster named ingest" in r.stderr


def test_accepts_the_cluster_terraform_created(tmp_path: Path) -> None:
    state = '{"resources": [{"type": "kind_cluster", "name": "ingest"}]}'
    r = run(tmp_path, clusters="ingest", state=state)
    assert r.returncode == 0, r.stderr


def test_ignores_other_clusters(tmp_path: Path) -> None:
    r = run(tmp_path, clusters="ingest-other")
    assert r.returncode == 0, r.stderr
