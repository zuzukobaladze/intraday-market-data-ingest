#!/usr/bin/env bash
# Proof run: one brand-new headless Claude Code session, given only a one-line prompt,
# works in a fresh worktree of origin/main; its event stream is saved for scoring.
#   make proof-run NAME=<slug> PROMPT="<one line>" [MODEL=<model>] [MINUTES=120]
#   tools/proof-run.sh <slug> "<one line>"     (from inside the repository)
#
# - Worktree ../<repo>-proof-<slug> beside the main checkout, on branch proof/<slug>,
#   cut from a freshly fetched origin/main. The session starts there, so that worktree
#   is its project directory: the project hooks (.claude/settings.json) take their root
#   from it and guard it. `claude -p` skips the workspace trust dialog (claude --help),
#   so the hooks run in the new directory; docs/evidence/guard-fresh-worktree-*.txt
#   shows it.
# - The prompt is passed exactly as given: no system prompt, hints or context added.
#   Only the project's settings load (--setting-sources project): no user settings,
#   plugins or hooks of this machine, no local override (the CLI also looks for the main
#   checkout's .claude/settings.local.json), no MCP servers, no user CLAUDE.md or rules,
#   no auto-memory (worktrees share the main checkout's memory directory), and the
#   session is not saved under ~/.claude. The evidence file lists what the session did
#   load; a CLAUDE.md in a directory above the worktree would still load.
#   The model is the CLI's default unless MODEL is set; the init event says which ran.
# - The raw event stream ../<repo>-proof-runs/<slug>.jsonl and its rendering <slug>.md
#   stay outside any repository: a transcript can hold provider payloads whose terms
#   forbid redistribution. Review it before committing a copy.
# - Wall-clock limit MINUTES (default 120; LIMIT_SECONDS overrides it, for tests); the
#   CLI has no turn or time limit. A stopped session's child processes may keep running,
#   and containers it started with make db or make s3 outlive every run.
#
# Refuses (exit 2): a missing or malformed slug or prompt, INGEST_SHARED_CHANGE set, the
# worktree, branch or transcript already there, or .claude/settings.local.json (where
# the maintainer override lives) present in the new worktree.
#
# Safety. The session runs as you, with your files, network and credentials. It may
# edit files in its worktree, run any shell command and use the web; anything else that
# would ask for permission is denied, since nobody is there to answer. Its rules deny
# docker, kubectl, helm, kind, terraform, gh, git push, sudo and make
# up/down/chaos/backfill/grafana (make db and make s3 stay usable), and its environment
# hides the kubeconfig, git credentials and gh login. These are speed bumps, not a
# boundary: a shell command can reach any file you can read (~/.ssh, ~/.kube/config)
# and send it anywhere, or name a credential explicitly. The controls are the model
# following AGENTS.md and a human reviewing the transcript and the worktree before
# anything is pushed. For an untrusted prompt or provider, run this in a VM or as a
# separate OS user.
set -euo pipefail

die() {
	echo "proof-run: $*" >&2
	exit 2
}

slug=${1:-}
prompt=${2:-}
minutes=${MINUTES:-120}
[ -n "$slug" ] && [ -n "$prompt" ] || die 'usage: make proof-run NAME=<slug> PROMPT="<one line>"'
case $slug in [a-z0-9]*[a-z0-9] | [a-z0-9]) ;; *) die "NAME '$slug': use a-z, 0-9 and -" ;; esac
case $slug in *[!a-z0-9-]*) die "NAME '$slug': use a-z, 0-9 and -" ;; esac
case $prompt in *$'\n'*) die "PROMPT must be one line" ;; esac
case $minutes in '' | *[!0-9]* | 0) die "MINUTES must be a positive whole number" ;; esac
limit=${LIMIT_SECONDS:-$((minutes * 60))}
case $limit in '' | *[!0-9]* | 0) die "LIMIT_SECONDS must be a positive whole number" ;; esac
[ -z "${INGEST_SHARED_CHANGE+set}" ] ||
	die "INGEST_SHARED_CHANGE is set; a proof run is a source change, never a shared change: unset it"
command -v claude >/dev/null || die "claude not found on PATH"

# The main checkout, also when this runs from a linked worktree.
main=$(dirname "$(git rev-parse --path-format=absolute --git-common-dir)")
wt=$(dirname "$main")/$(basename "$main")-proof-$slug
runs=$(dirname "$main")/$(basename "$main")-proof-runs
raw=$runs/$slug.jsonl
md=$runs/$slug.md
branch=proof/$slug
[ ! -e "$wt" ] || die "$wt already exists; remove it (git worktree remove) or use another NAME"
! git -C "$main" show-ref --verify --quiet "refs/heads/$branch" || die "branch $branch already exists"
[ ! -e "$raw" ] || die "$raw already exists; use another NAME"

git -C "$main" fetch --quiet origin main
git -C "$main" worktree add --quiet --no-track -b "$branch" "$wt" origin/main
[ ! -e "$wt/.claude/settings.local.json" ] ||
	die "$wt/.claude/settings.local.json exists (it can turn the guard off); worktree left for inspection"
mkdir -p "$runs"
gh_dir=$(mktemp -d)
# The user's own instruction files load even with --setting-sources project (the CLI's
# /context lists ~/.claude/CLAUDE.md); keep them out.
cfg=${CLAUDE_CONFIG_DIR:-$HOME/.claude}
excludes=$(python3 -c 'import json, sys; print(json.dumps({"claudeMdExcludes": sys.argv[1:]}))' \
	"$cfg/CLAUDE.md" "$cfg/rules/**")

cmd=(claude -p --output-format stream-json --verbose --include-hook-events
	--setting-sources project --settings "$excludes" --strict-mcp-config --no-session-persistence
	--permission-mode acceptEdits --permission-prompts none
	--allowedTools Bash WebFetch WebSearch
	--disallowedTools "Bash(docker *)" "Bash(kubectl *)" "Bash(helm *)" "Bash(kind *)"
	"Bash(terraform *)" "Bash(gh *)" "Bash(git push)" "Bash(git push *)" "Bash(sudo *)"
	"Bash(make up)" "Bash(make up *)" "Bash(make down)" "Bash(make down *)"
	"Bash(make chaos)" "Bash(make chaos *)" "Bash(make backfill)" "Bash(make backfill *)"
	"Bash(make grafana)" "Bash(make grafana *)")
[ -z "${MODEL:-}" ] || cmd+=(--model "$MODEL")
cmd+=(-- "$prompt")
shown=$(printf '%q ' "${cmd[@]}")
shown=${shown% }

echo "worktree:   $wt (branch $branch from origin/main)"
echo "session:    run in the worktree, stdin closed; CLAUDE* variables removed; no auto-memory"
echo "            or user CLAUDE.md; no kubeconfig, git credentials or gh login in its environment"
echo "limit:      $limit s wall clock"
echo "command:    $shown"
echo "transcript: $raw (follow with: tail -f)"

start=$(date +%s)
status=0
(
	cd "$wt"
	# Variables of a Claude Code session this is started from (CLAUDE_CODE_SIMPLE turns
	# hooks off, CLAUDE_PROJECT_DIR moves the guard's root) must not reach the new one;
	# CLAUDE_CONFIG_DIR (where your login lives) stays.
	for v in $(compgen -e); do
		case $v in CLAUDE_CONFIG_DIR) ;; CLAUDE*) unset "$v" ;; esac
	done
	unset GH_TOKEN GITHUB_TOKEN GH_ENTERPRISE_TOKEN GITHUB_ENTERPRISE_TOKEN
	# The auto-memory directory holds the maintainer's private notes.
	export CLAUDE_CODE_DISABLE_AUTO_MEMORY=1
	# Speed bumps, not a boundary (see Safety above):
	export KUBECONFIG=/dev/null # a stray kubectl finds no cluster
	export GH_CONFIG_DIR=$gh_dir # gh finds no login
	# git: no credential helper, no prompt, ssh refused, origin's push URL points nowhere;
	# local commits, diffs and the scope check still work.
	export GIT_TERMINAL_PROMPT=0 GIT_CONFIG_COUNT=2 \
		GIT_CONFIG_KEY_0=credential.helper GIT_CONFIG_VALUE_0= \
		GIT_CONFIG_KEY_1=remote.origin.pushurl GIT_CONFIG_VALUE_1=/nonexistent/proof-runs-do-not-push
	export GIT_SSH_COMMAND="sh -c 'echo proof-run: ssh is off in this session >&2; exit 1'"
	# perl's alarm survives exec: the session gets SIGALRM after the limit.
	exec perl -e 'alarm shift; exec @ARGV or die "proof-run: cannot run $ARGV[0]: $!\n"' \
		"$limit" "${cmd[@]}"
) >"$raw" </dev/null || status=$?
elapsed=$(($(date +%s) - start))
rmdir "$gh_dir" 2>/dev/null || true

model=$(python3 - "$raw" "$md" "$slug" "$prompt" "$shown" <<'PY'
import json
import sys

raw, md, slug, prompt, command = sys.argv[1:6]
LIMIT = 2000


def fence(text: str, lang: str = "") -> str:
    longest = run = 0
    for ch in text:
        run = run + 1 if ch == "`" else 0
        longest = max(longest, run)
    f = "`" * max(3, longest + 1)
    return f"{f}{lang}\n{text.rstrip()}\n{f}"


def cut(text: str) -> str:
    if len(text) <= LIMIT:
        return text
    return f"{text[:LIMIT]}\n[... {len(text) - LIMIT} of {len(text)} characters cut]"


def as_text(content: object) -> str:
    if isinstance(content, str):
        return content
    parts = []
    for c in content or []:
        is_text = isinstance(c, dict) and c.get("type") == "text"
        parts.append(c.get("text", "") if is_text else f"[{c.get('type')}]")
    return "\n".join(parts)


model = "unknown"
out = [f"# Proof run: {slug}", "", f"Prompt: {prompt}", "", "Command:", "", fence(command)]
with open(raw, encoding="utf-8", errors="replace") as f:
    for line in f:
        try:
            ev = json.loads(line)
        except ValueError:
            ev = None
        if not isinstance(ev, dict):
            out += ["", "## Unparsed line", "", fence(cut(line.rstrip("\n")))]
            continue
        kind, sub = ev.get("type"), ev.get("subtype")
        who = "Subagent" if ev.get("parent_tool_use_id") else "Assistant"
        if kind == "system" and sub == "init":
            model = ev.get("model") or model
            memory = ev.get("memory_paths") or "none"
            out += ["", f"Model: {model}", "", f"Auto-memory: {memory}"]
        elif kind == "system" and sub == "hook_response":
            body = ev.get("output") or ""
            out += ["", f"### Hook {ev.get('hook_name')}: exit {ev.get('exit_code')}"]
            if body:
                out += ["", fence(cut(body))]
        elif kind == "assistant":
            for c in ev.get("message", {}).get("content", []):
                if c.get("type") == "text" and c.get("text", "").strip():
                    out += ["", f"## {who}", "", c["text"]]
                elif c.get("type") == "tool_use":
                    args = json.dumps(c.get("input"), indent=2, ensure_ascii=False)
                    out += ["", f"### {who} tool call: {c.get('name')}", ""]
                    out += [fence(args, "json")]
        elif kind == "user":
            content = ev.get("message", {}).get("content", [])
            for c in content if isinstance(content, list) else []:
                if c.get("type") == "tool_result":
                    err = " (error)" if c.get("is_error") else ""
                    out += ["", f"### Tool result{err}", ""]
                    out += [fence(cut(as_text(c.get("content"))))]
        elif kind == "result":
            out += ["", f"## Result: {sub}", ""]
            out += [f"Turns: {ev.get('num_turns')}; duration: {ev.get('duration_ms')} ms"]
            for d in ev.get("permission_denials") or []:
                args = json.dumps(d.get("tool_input"), ensure_ascii=False)
                out += ["", f"Permission denied: {d.get('tool_name')} {cut(args)}"]
            if ev.get("result"):
                out += ["", ev["result"]]
with open(md, "w", encoding="utf-8") as f:
    f.write("\n".join(out) + "\n")
print(model)
PY
) || model="unknown (rendering failed, see above)"

echo "model:      $model (${MODEL:+from MODEL=}${MODEL:-the CLI default})"
echo "elapsed:    $((elapsed / 60)) min $((elapsed % 60)) s"
[ "$status" -ne 142 ] || echo "stopped:    the $limit s limit was reached"
echo "transcript: $raw"
echo "rendered:   $md"
echo "worktree:   $wt (this launcher pushes nothing; review before you push)"
echo "command:    $shown"
exit "$status"
