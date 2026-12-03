import subprocess
from pathlib import Path

import pytest

from ingest.cli import main
from ingest.devtools.scope import classify


@pytest.mark.parametrize(
    ("changed", "expected"),
    [
        (["sources/a/source.yaml", "sources/a/fixtures/x/n.raw"], "source"),
        (["sources/a/source.yaml", "sources/b/source.yaml"], "shared"),
        (["sources/a/scraper.py", "src/ingest/x.py"], "shared"),
        ([], "source"),
        (["sources/__init__.py"], "shared"),
        (["sources/a"], "shared"),
        (["sources/../src/ingest/x.py"], "shared"),
        (["sources/_x/a.py"], "shared"),
        (["sources/.x/a.py"], "shared"),
        (["sources/__pycache__/a.pyc"], "shared"),
        (["sources/A/a.py"], "shared"),
        (["sources/1a/a.py"], "shared"),
        (["sources/conftest.py"], "shared"),
        (["sources/demo_x/a.py"], "source"),
        # A new source is scheduled from its manifest: no deployment change needed.
        (
            [
                "sources/new/source.yaml",
                "sources/new/scraper.py",
                "sources/new/fixtures/prices/normal.raw",
                "sources/new/expected/prices/normal.json",
            ],
            "source",
        ),
        (["deploy/Dockerfile"], "shared"),
        (["deploy/chart/ingest/values.yaml"], "shared"),
        (["deploy/terraform/cluster/main.tf"], "shared"),
        (["deploy/scripts/chaos.sh"], "shared"),
        (["sources/new/source.yaml", "deploy/chart/ingest/values.yaml"], "shared"),
    ],
)
def test_classify(changed: list[str], expected: str) -> None:
    assert classify(changed) == expected


def git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=repo,
        check=True,
        capture_output=True,
    )


def write(repo: Path, rel: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(rel)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    git(tmp_path, "init", "-b", "main")
    write(tmp_path, "README.md")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-m", "base")
    git(tmp_path, "checkout", "-b", "feature")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def commit(repo: Path, *paths: str) -> None:
    for p in paths:
        write(repo, p)
    git(repo, "add", ".")
    git(repo, "commit", "-m", "change")


def test_check_scope_passes_for_one_source(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    commit(repo, "sources/a/source.yaml")
    assert main(["check-scope", "--base", "main"]) == 0
    assert "source" in capsys.readouterr().out


def test_check_scope_fails_and_lists_out_of_scope_paths(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    commit(repo, "sources/a/source.yaml", "src/ingest/x.py")
    assert main(["check-scope", "--base", "main"]) == 1
    out = capsys.readouterr().out
    assert "src/ingest/x.py" in out
    assert "shared-change" in out


def test_check_scope_allow_shared(repo: Path) -> None:
    commit(repo, "src/ingest/x.py")
    assert main(["check-scope", "--base", "main", "--allow-shared"]) == 0


def test_check_scope_two_sources_says_one_pull_request_one_source(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    commit(repo, "sources/a/source.yaml", "sources/b/source.yaml")
    assert main(["check-scope", "--base", "main"]) == 1
    assert "one source" in capsys.readouterr().out


def test_check_scope_ignores_changes_made_on_base_after_divergence(
    repo: Path,
) -> None:
    commit(repo, "sources/a/source.yaml")
    git(repo, "checkout", "main")
    commit(repo, "src/ingest/later.py")
    git(repo, "checkout", "feature")
    assert main(["check-scope", "--base", "main"]) == 0


def test_check_scope_unknown_base_is_a_usage_error(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["check-scope", "--base", "nope"]) == 2
    assert "nope" in capsys.readouterr().err


def test_check_scope_sees_a_file_moved_out_of_shared_code(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(repo, "tests/contract/test_sources.py")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "shared file")
    git(repo, "branch", "-f", "main")
    (repo / "sources" / "a" / "fixtures").mkdir(parents=True)
    git(repo, "mv", "tests/contract/test_sources.py", "sources/a/fixtures/old.json")
    git(repo, "commit", "-m", "move")
    assert main(["check-scope", "--base", "main"]) == 1
    assert "tests/contract/test_sources.py" in capsys.readouterr().out


def test_check_scope_head_option(repo: Path) -> None:
    commit(repo, "src/ingest/x.py")
    git(repo, "branch", "other", "main")
    assert main(["check-scope", "--base", "main", "--head", "other"]) == 0
    assert main(["check-scope", "--base", "main", "--head", "feature"]) == 1


def test_standalone_script_needs_no_project_imports(repo: Path) -> None:
    script = Path(__file__).resolve().parents[2] / "src/ingest/devtools/scope.py"
    commit(repo, "src/ingest/x.py")

    def run(*extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                "python3",
                "-I",
                str(script),
                "--base",
                "main",
                "--head",
                "feature",
                *extra,
            ],
            cwd=repo,
            capture_output=True,
            text=True,
            check=False,
        )

    assert run().returncode == 1
    assert run("--allow-shared").returncode == 0


def test_check_scope_counts_untracked_and_uncommitted_work(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(repo, ".gitignore")
    (repo / ".gitignore").write_text("scratch/\n")
    git(repo, "add", ".gitignore")
    git(repo, "commit", "-m", "ignore")
    capsys.readouterr()
    write(repo, "sources/a/source.yaml")  # untracked
    write(repo, "scratch/notes.md")  # ignored: never part of a pull request
    assert main(["check-scope", "--base", "main"]) == 1  # .gitignore is committed
    git(repo, "branch", "-f", "main")
    capsys.readouterr()
    assert main(["check-scope", "--base", "main"]) == 0
    assert "source change (1 files)" in capsys.readouterr().out
    (repo / "README.md").write_text("edited, not committed")
    assert main(["check-scope", "--base", "main"]) == 1
    assert "README.md" in capsys.readouterr().out


def test_check_scope_with_head_is_commit_range_only(repo: Path) -> None:
    commit(repo, "sources/a/source.yaml")
    write(repo, "src/ingest/x.py")  # untracked: not part of the commit range
    assert main(["check-scope", "--base", "main", "--head", "feature"]) == 0
    assert main(["check-scope", "--base", "main"]) == 1
