"""The agent hooks under .claude/hooks, run as Claude Code runs them: JSON on stdin."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

HOOKS = Path(__file__).resolve().parents[2] / ".claude" / "hooks"


def run(
    script: str, payload: dict[str, object] | str, cwd: Path, **env: str
) -> subprocess.CompletedProcess[str]:
    base = {
        k: v
        for k, v in os.environ.items()
        if k not in ("INGEST_SHARED_CHANGE", "CLAUDE_PROJECT_DIR")
    }
    base["CLAUDE_PROJECT_DIR"] = str(cwd)
    return subprocess.run(
        [sys.executable, str(HOOKS / script)],
        input=payload if isinstance(payload, str) else json.dumps(payload),
        capture_output=True,
        text=True,
        cwd=cwd,
        env={**base, **env},
        check=False,
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / "sources" / "a").mkdir(parents=True)
    (tmp_path / "docs").mkdir()
    (tmp_path / "src").mkdir()
    (tmp_path / "scratch").mkdir()
    (tmp_path / ".gitignore").write_text("scratch/\n.claude/settings.local.json\n")
    git(tmp_path, "init", "-b", "main")
    return tmp_path


def guard(repo: Path, rel: str | Path, **env: str) -> subprocess.CompletedProcess[str]:
    path = rel if isinstance(rel, Path) else repo / rel
    return run(
        "guard_paths.py",
        {"cwd": str(repo), "tool_input": {"file_path": str(path)}},
        repo,
        **env,
    )


@pytest.mark.parametrize(
    "rel", ["sources/a/scraper.py", "sources/new/x.py", "scratch/notes.md"]
)
def test_guard_allows_source_folders_and_ignored_paths(repo: Path, rel: str) -> None:
    assert guard(repo, rel).returncode == 0


@pytest.mark.parametrize(
    "rel",
    ["sources/__init__.py", "sources/conftest.py", "docs/x.md", "sources/_x/a.py"],
)
def test_guard_mirrors_the_gate(repo: Path, rel: str) -> None:
    assert guard(repo, rel).returncode == 2


def test_guard_blocks_shared_code_with_instructions(repo: Path) -> None:
    r = guard(repo, "src/x.py")
    assert r.returncode == 2
    assert "sources/<id>/" in r.stderr
    assert "shared-change" in r.stderr
    assert "stop and tell the human" in r.stderr
    assert "INGEST_SHARED_CHANGE=1" in r.stderr


def test_guard_override_variable(repo: Path) -> None:
    assert guard(repo, "src/x.py", INGEST_SHARED_CHANGE="1").returncode == 0
    assert guard(repo, "src/x.py", INGEST_SHARED_CHANGE="0").returncode == 2


def test_guard_ignores_paths_outside_the_repository(
    repo: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    outside = tmp_path_factory.mktemp("elsewhere") / "notes.txt"
    assert guard(repo, outside).returncode == 0


def test_guard_blocks_traversal_out_of_sources(repo: Path) -> None:
    assert guard(repo, "sources/a/../../src/x.py").returncode == 2


def test_guard_blocks_symlink_escape(repo: Path) -> None:
    (repo / "sources" / "a" / "link").symlink_to(repo / "src")
    assert guard(repo, "sources/a/link/x.py").returncode == 2


def test_guard_ignores_input_without_a_path(repo: Path) -> None:
    assert (
        run("guard_paths.py", {"cwd": str(repo), "tool_input": {}}, repo).returncode
        == 0
    )


def git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=repo,
        check=True,
        capture_output=True,
    )


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-b", "main")
    (tmp_path / "Makefile").write_text("check:\n\t@echo FAILING CHECK >&2; exit 1\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-m", "base")
    return tmp_path


def stop(repo: Path, **payload: object) -> subprocess.CompletedProcess[str]:
    return run("check_before_stop.py", {"cwd": str(repo), **payload}, repo)


def test_stop_clean_tree_does_not_run_checks(git_repo: Path) -> None:
    assert stop(git_repo).returncode == 0


def test_stop_hook_active_does_not_loop(git_repo: Path) -> None:
    (git_repo / "x.txt").write_text("dirty")
    assert stop(git_repo, stop_hook_active=True).returncode == 0


def test_stop_blocks_with_the_tail_of_a_failing_check(git_repo: Path) -> None:
    (git_repo / "x.txt").write_text("dirty")
    r = stop(git_repo)
    assert r.returncode == 2
    assert "FAILING CHECK" in r.stderr
    # Never an order to fix shared code: the way out of a failure outside the folder.
    assert "outside your sources/<id>/" in r.stderr
    assert "do not edit shared code" in r.stderr
    assert "tell the human what failed and what you tried" in r.stderr


def test_stop_passes_when_checks_pass(git_repo: Path) -> None:
    (git_repo / "Makefile").write_text("check:\n\t@true\n")
    assert stop(git_repo).returncode == 0


def test_guard_checks_notebook_path(repo: Path) -> None:
    def notebook(rel: str) -> int:
        payload: dict[str, object] = {
            "cwd": str(repo),
            "tool_input": {"notebook_path": str(repo / rel)},
        }
        return run("guard_paths.py", payload, repo).returncode

    assert notebook("src/n.ipynb") == 2
    assert notebook("sources/a/n.ipynb") == 0


def test_stop_hook_is_given_time_to_run_make_check() -> None:
    settings = json.loads((HOOKS.parent / "settings.json").read_text())
    entry = settings["hooks"]["Stop"][0]["hooks"][0]
    assert entry["timeout"] >= 300


def test_guard_blocks_ignored_paths_under_dot_claude(repo: Path) -> None:
    # An agent must not be able to write the override file, even where git ignores it.
    assert guard(repo, ".claude/settings.local.json").returncode == 2
    assert guard(repo, "scratch/notes.md").returncode == 0


@pytest.mark.parametrize(
    "rel",
    [".CLAUDE/settings.local.json", ".Claude/settings.local.json", "."],
)
def test_guard_dot_claude_is_case_insensitive_and_root_is_blocked(
    repo: Path, rel: str
) -> None:
    (repo / ".gitignore").write_text(".CLAUDE/\n.Claude/\n")
    assert guard(repo, rel).returncode == 2


def assert_dot_claude_message(r: subprocess.CompletedProcess[str]) -> None:
    assert r.returncode == 2
    assert "Only a human edits .claude/" in r.stderr
    assert "to the human as a patch" in r.stderr


@pytest.mark.parametrize(
    "rel",
    [
        ".claude/settings.local.json",
        ".claude/hooks/guard_paths.py",
        ".claude/skills/add-source/SKILL.md",
        ".CLAUDE/settings.json",
    ],
)
def test_guard_blocks_dot_claude_also_under_the_override(repo: Path, rel: str) -> None:
    # Only a human edits .claude/: the hooks, the override's settings, the skill.
    assert_dot_claude_message(guard(repo, rel, INGEST_SHARED_CHANGE="1"))


def test_guard_dot_claude_message_without_the_override(repo: Path) -> None:
    assert_dot_claude_message(guard(repo, ".claude/settings.json"))


@pytest.mark.parametrize("rel", ["src/x.py", "docs/x.md", "sources/a/source.yaml"])
def test_guard_override_still_allows_shared_paths(repo: Path, rel: str) -> None:
    assert guard(repo, rel, INGEST_SHARED_CHANGE="1").returncode == 0


def test_guard_override_still_fails_open(
    repo: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    outside = tmp_path_factory.mktemp("elsewhere") / ".claude" / "settings.json"
    assert guard(repo, outside, INGEST_SHARED_CHANGE="1").returncode == 0
    for malformed in ("not json", "[]"):
        r = run("guard_paths.py", malformed, repo, INGEST_SHARED_CHANGE="1")
        assert r.returncode == 0


@pytest.mark.parametrize("key", ["file_path", "notebook_path"])
def test_guard_blocks_dot_claude_for_both_path_keys_under_the_override(
    repo: Path, key: str
) -> None:
    payload: dict[str, object] = {
        "cwd": str(repo),
        "tool_input": {key: str(repo / ".claude" / "x.ipynb")},
    }
    assert_dot_claude_message(
        run("guard_paths.py", payload, repo, INGEST_SHARED_CHANGE="1")
    )


def test_guard_override_resolves_into_dot_claude(repo: Path) -> None:
    (repo / ".claude").mkdir()
    (repo / "sources" / "a" / "link").symlink_to(Path("../../.claude"))
    for rel in ("sources/a/link/settings.json", "sources/a/../../.claude/x.json"):
        assert_dot_claude_message(guard(repo, rel, INGEST_SHARED_CHANGE="1"))
    # The project root itself is not under .claude/: unchanged, allowed.
    assert guard(repo, ".", INGEST_SHARED_CHANGE="1").returncode == 0
