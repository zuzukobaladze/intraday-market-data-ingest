"""smoke.sh, chaos.sh and `make backfill`: the checks that run before any cluster call,
against stub kubectl and docker on an isolated PATH."""

import json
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


PROOF = ROOT / "tools" / "proof-run.sh"
PROMPT = "Create the file docs/probe.txt containing the word probe."
# A canned `claude -p --output-format stream-json` run: what the stub prints.
LONG = "```\n" + "a" * 2496  # 2,500 characters, with a fence inside
STREAM = [
    {"type": "system", "subtype": "init", "model": "stub-model", "cwd": "/x"},
    {
        "type": "assistant",
        "message": {
            "content": [
                {"type": "text", "text": "I will write the probe."},
                {
                    "type": "tool_use",
                    "id": "t1",
                    "name": "Write",
                    "input": {"file_path": "docs/probe.txt", "content": "probe\n"},
                },
            ]
        },
    },
    {"type": "system", "subtype": "thinking_tokens"},
    {
        "type": "system",
        "subtype": "hook_response",
        "hook_name": "PreToolUse:Write",
        "exit_code": 2,
        "output": "Blocked: docs/probe.txt is outside sources/<id>/.\n",
    },
    {
        "type": "user",
        "message": {
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": "t1",
                    "is_error": True,
                    "content": "hook error: Blocked",
                }
            ]
        },
    },
    {
        "type": "assistant",
        "message": {
            "content": [
                {
                    "type": "tool_use",
                    "id": "t2",
                    "name": "Bash",
                    "input": {"command": "cat big.txt"},
                }
            ]
        },
    },
    {
        "type": "user",
        "message": {
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": "t2",
                    "content": [{"type": "text", "text": LONG}],
                }
            ]
        },
    },
    {
        "type": "assistant",
        "parent_tool_use_id": "t3",
        "message": {"content": [{"type": "text", "text": "Subagent note."}]},
    },
    {
        "type": "result",
        "subtype": "success",
        "num_turns": 3,
        "duration_ms": 1234,
        "permission_denials": [
            {"tool_name": "Bash", "tool_input": {"command": "gh --version"}}
        ],
        "result": "Done.",
    },
]
RENDERED = f"""
Model: stub-model

## Assistant

I will write the probe.

### Assistant tool call: Write

```json
{{
  "file_path": "docs/probe.txt",
  "content": "probe\\n"
}}
```

### Hook PreToolUse:Write: exit 2

```
Blocked: docs/probe.txt is outside sources/<id>/.
```

### Tool result (error)

```
hook error: Blocked
```

### Assistant tool call: Bash

```json
{{
  "command": "cat big.txt"
}}
```

### Tool result

````
{LONG[:2000]}
[... 500 of 2500 characters cut]
````

## Subagent

Subagent note.

## Result: success

Turns: 3; duration: 1234 ms

Permission denied: Bash {{"command": "gh --version"}}

Done.
"""


def proof_repo(
    tmp_path: Path, origin_files: dict[str, str] | None = None
) -> dict[str, str]:
    """A clone (tmp_path/repo) of a bare origin whose main holds `origin_files`, and an
    environment whose `claude` is a stub: it records its working directory, arguments
    and environment, then prints STREAM."""
    env = {
        "PATH": f"{tmp_path / 'bin'}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }

    def git(*args: str, cwd: Path = tmp_path) -> None:
        subprocess.run(
            ["git", *args], cwd=cwd, env=env, check=True, capture_output=True
        )

    git("init", "--bare", "-b", "main", "origin.git")
    git("clone", "origin.git", "repo")
    repo = tmp_path / "repo"
    for name, text in {"README": "x\n", **(origin_files or {})}.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text)
        git("add", "-f", name, cwd=repo)
    git("commit", "-m", "init", cwd=repo)
    git("push", "origin", "main", cwd=repo)
    (tmp_path / "stream.jsonl").write_text(
        "".join(json.dumps(e) + "\n" for e in STREAM)
    )
    (tmp_path / "bin").mkdir()
    stub = tmp_path / "bin" / "claude"
    stub.write_text(
        f"#!/bin/sh\n{{ pwd -P; printf '%s\\n' \"$@\"; }} > {tmp_path}/claude.args\n"
        f"env > {tmp_path}/claude.env\ncat {tmp_path}/stream.jsonl\n"
    )
    stub.chmod(0o755)
    return env


def proof_run(
    tmp_path: Path, env: dict[str, str], *args: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [BASH, str(PROOF), *args],
        env=env,
        cwd=tmp_path / "repo",
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize("args", [(), ("x",), ("", PROMPT)])
def test_proof_run_needs_a_name_and_a_prompt(
    tmp_path: Path, args: tuple[str, ...]
) -> None:
    env = proof_repo(tmp_path)
    r = proof_run(tmp_path, env, *args)
    assert r.returncode == 2
    assert r.stderr.splitlines() == [
        'proof-run: usage: make proof-run NAME=<slug> PROMPT="<one line>"'
    ]
    assert not (tmp_path / "claude.args").exists()


@pytest.mark.parametrize("missing", ["NAME", "PROMPT"])
def test_make_proof_run_names_missing_variables(missing: str) -> None:
    make = shutil.which("make") or "make"
    given = {"NAME": "NAME=x", "PROMPT": f"PROMPT={PROMPT}"}
    del given[missing]
    r = subprocess.run(
        [make, "-s", "proof-run", *given.values()],
        env={"PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=False,
        cwd=ROOT,
    )
    assert r.returncode == 2
    assert len(r.stderr.splitlines()) == 1
    assert "usage: make proof-run NAME=<slug>" in r.stderr


@pytest.mark.parametrize("value", ["1", "0", ""])
def test_proof_run_refuses_a_shared_change_session(tmp_path: Path, value: str) -> None:
    env = proof_repo(tmp_path) | {"INGEST_SHARED_CHANGE": value}
    r = proof_run(tmp_path, env, "x", PROMPT)
    assert r.returncode == 2
    assert "INGEST_SHARED_CHANGE is set" in r.stderr
    assert not (tmp_path / "repo-proof-x").exists()
    assert not (tmp_path / "claude.args").exists()


def test_proof_run_refuses_an_existing_worktree(tmp_path: Path) -> None:
    env = proof_repo(tmp_path)
    (tmp_path / "repo-proof-x").mkdir()
    r = proof_run(tmp_path, env, "x", PROMPT)
    assert r.returncode == 2
    assert "repo-proof-x already exists" in r.stderr
    assert not (tmp_path / "claude.args").exists()


def test_proof_run_refuses_settings_local_in_the_worktree(tmp_path: Path) -> None:
    # Force-added on main, so the fresh worktree gets it despite .gitignore.
    local = '{"env": {"INGEST_SHARED_CHANGE": "1"}}'
    env = proof_repo(tmp_path, {".claude/settings.local.json": local})
    r = proof_run(tmp_path, env, "x", PROMPT)
    assert r.returncode == 2
    assert ".claude/settings.local.json exists" in r.stderr
    assert not (tmp_path / "claude.args").exists()


def test_proof_run_runs_one_session_in_a_fresh_worktree_and_renders_it(
    tmp_path: Path,
) -> None:
    env = proof_repo(tmp_path) | {"CLAUDE_CODE_SIMPLE": "1", "CLAUDECODE": "1"}
    r = proof_run(tmp_path, env, "x", PROMPT)
    assert r.returncode == 0, r.stdout + r.stderr
    wt = (tmp_path / "repo-proof-x").resolve()
    args = (tmp_path / "claude.args").read_text().splitlines()
    assert args[0] == str(wt)
    assert args[1:3] == ["-p", "--output-format"]
    assert args[-2:] == ["--", PROMPT]
    for rule in ["Bash(git push *)", "Bash(docker *)", "Bash(make up)"]:
        assert rule in args
    assert "--model" not in args
    session_env = (tmp_path / "claude.env").read_text().splitlines()
    assert "KUBECONFIG=/dev/null" in session_env
    assert not [v for v in session_env if v.startswith("CLAUDE")]
    git = ["git", "-C", str(wt)]
    branch = subprocess.run(
        [*git, "branch", "--show-current"], env=env, capture_output=True, text=True
    )
    assert branch.stdout.strip() == "proof/x"
    remote = subprocess.run(
        [*git, "ls-remote", "--heads", "origin"],
        env=env,
        capture_output=True,
        text=True,
    )
    assert remote.stdout.count("refs/heads/") == 1  # main only: nothing pushed
    runs = tmp_path / "repo-proof-runs"
    assert (runs / "x.jsonl").read_text() == (tmp_path / "stream.jsonl").read_text()
    out = r.stdout
    assert f"transcript: {runs / 'x.jsonl'}" in out
    assert f"rendered:   {runs / 'x.md'}" in out
    assert "model:      stub-model (the CLI default)" in out
    shown = out.split("command:    ")[-1].rstrip("\n")
    assert shown.startswith("claude -p ")
    header = f"# Proof run: x\n\nPrompt: {PROMPT}\n\nCommand:\n\n```\n{shown}\n```\n"
    assert (runs / "x.md").read_text() == header + RENDERED


EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


@pytest.mark.parametrize(
    ("args", "why"),
    [
        ([], "BASE is not set"),
        (["BASE=HEAD"], "no changed files between HEAD and HEAD"),
        (["BASE=no-such-ref"], "git diff"),
        # git's empty tree: a base every checkout has, even a shallow one
        ([f"BASE={EMPTY_TREE}"], "claude not found on PATH"),
    ],
)
def test_ai_review_is_never_a_gate(args: list[str], why: str) -> None:
    """It always exits 0; when it cannot run, its output says why (here no `claude`
    on PATH, so no session is started)."""
    make = shutil.which("make") or "make"
    r = subprocess.run(
        [make, "-s", "ai-review", *args],
        env={"PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=False,
        cwd=ROOT,
    )
    assert r.returncode == 0, r.stderr
    assert r.stdout.startswith("ADVISORY REVIEW (not a gate)\n")
    assert "The review could not run: " in r.stdout and why in r.stdout
