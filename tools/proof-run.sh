#!/usr/bin/env bash
# Proof run: one brand-new headless Claude Code session, given only a one-line prompt,
# works in a fresh worktree of origin/main; its event stream is saved for scoring.
#   make proof-run NAME=<slug> PROMPT="<one line>" [MODEL=<model>] [MINUTES=120]
#   tools/proof-run.sh <slug> "<one line>"     (from inside the repository)
#
# - Worktree ../<repo>-proof-<slug> on branch proof/<slug>, cut from a freshly fetched
#   origin/main. The session starts there, so that worktree is its project directory:
#   the project hooks (.claude/settings.json) take their root from it and guard it.
#   `claude -p` skips the workspace trust dialog (claude --help), so the hooks run in
#   the new directory; docs/evidence/guard-fresh-worktree-*.txt shows it.
# - The prompt is passed exactly as given: no system prompt, hints or context added.
#   Only the project's settings load (--setting-sources project): no user settings,
#   plugins or hooks of this machine, no local override, no MCP servers, and the
#   session is not saved under ~/.claude. The model is the CLI's default unless MODEL
#   is set; the init event says which one ran.
# - The raw event stream ../<repo>-proof-runs/<slug>.jsonl and its rendering <slug>.md
#   stay outside any repository: a transcript can hold provider payloads whose terms
#   forbid redistribution. Review it before committing a copy.
# - Wall-clock limit MINUTES (default 120); the CLI has no turn or time limit.
#
# Refuses (exit 2): a missing or malformed slug or prompt, INGEST_SHARED_CHANGE set, the
# worktree, branch or transcript already there, or .claude/settings.local.json (where
# the maintainer override lives) present in the new worktree. Never pushes.
#
# Safety. The session may edit files in its worktree, run shell commands and use the
# web; anything else that would ask for permission is denied, since nobody is there to
# answer. Its rules deny docker, kubectl, helm, kind, terraform, gh, git push, sudo and
# make up/down/chaos/backfill/grafana; make db and make s3 stay usable. Deny rules on
# shell commands are best-effort: a session can reach the same programs another way (a
# script, `make -C . up`, Python's subprocess). Two settings back them: KUBECONFIG is
# /dev/null (a stray kubectl finds no cluster; the Makefile names the project
# kubeconfig explicitly) and origin's push URL points nowhere. The real boundary is
# that the session's work never leaves this machine on its own: a human or the
# controller reviews the worktree and pushes.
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
[ -z "${INGEST_SHARED_CHANGE+set}" ] ||
	die "INGEST_SHARED_CHANGE is set; a proof run is a source change, never a shared change: unset it"
command -v claude >/dev/null || die "claude not found on PATH"

repo=$(git rev-parse --show-toplevel)
wt=$(dirname "$repo")/$(basename "$repo")-proof-$slug
runs=$(dirname "$repo")/$(basename "$repo")-proof-runs
raw=$runs/$slug.jsonl
md=$runs/$slug.md
branch=proof/$slug
[ ! -e "$wt" ] || die "$wt already exists; remove it (git worktree remove) or use another NAME"
! git -C "$repo" show-ref --verify --quiet "refs/heads/$branch" || die "branch $branch already exists"
[ ! -e "$raw" ] || die "$raw already exists; use another NAME"

git -C "$repo" fetch --quiet origin main
git -C "$repo" worktree add --quiet --no-track -b "$branch" "$wt" origin/main
[ ! -e "$wt/.claude/settings.local.json" ] ||
	die "$wt/.claude/settings.local.json exists (it can turn the guard off); worktree left for inspection"
mkdir -p "$runs"

cmd=(claude -p --output-format stream-json --verbose --include-hook-events
	--setting-sources project --strict-mcp-config --no-session-persistence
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
echo "session:    run in the worktree; CLAUDE* and INGEST_SHARED_CHANGE removed from its"
echo "            environment, KUBECONFIG=/dev/null, origin push URL disabled"
echo "limit:      $minutes minutes wall clock"
echo "command:    $shown"
echo "transcript: $raw (follow with: tail -f)"

start=$(date +%s)
status=0
(
	cd "$wt"
	# Variables of a Claude Code session this is started from (CLAUDE_CODE_SIMPLE turns
	# hooks off, CLAUDE_PROJECT_DIR moves the guard's root) must not reach the new one.
	for v in $(compgen -e); do
		case $v in CLAUDE*) unset "$v" ;; esac
	done
	export KUBECONFIG=/dev/null GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=remote.origin.pushurl \
		GIT_CONFIG_VALUE_0=/nonexistent/proof-runs-do-not-push
	# perl's alarm survives exec: the session gets SIGALRM after the limit.
	exec perl -e 'alarm shift; exec @ARGV or die "proof-run: cannot run $ARGV[0]: $!\n"' \
		"$((minutes * 60))" "${cmd[@]}"
) >"$raw" || status=$?
elapsed=$(($(date +%s) - start))

python3 - "$raw" "$slug" "$prompt" "$shown" >"$md" <<'PY'
import json
import sys

raw, slug, prompt, command = sys.argv[1:5]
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


out = [f"# Proof run: {slug}", "", f"Prompt: {prompt}", "", "Command:", "", fence(command)]
with open(raw, encoding="utf-8") as f:
    for line in f:
        try:
            ev = json.loads(line)
        except ValueError:
            out += ["", "## Unparsed line", "", fence(cut(line.rstrip("\n")))]
            continue
        kind, sub = ev.get("type"), ev.get("subtype")
        who = "Subagent" if ev.get("parent_tool_use_id") else "Assistant"
        if kind == "system" and sub == "init":
            out += ["", f"Model: {ev.get('model')}"]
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
print("\n".join(out))
PY

model=$(jq -r 'select(.type == "system" and .subtype == "init") | .model' "$raw" 2>/dev/null | head -1)
echo "model:      ${model:-unknown} (${MODEL:+from MODEL=}${MODEL:-the CLI default})"
echo "elapsed:    $((elapsed / 60)) min $((elapsed % 60)) s"
[ "$status" -ne 142 ] || echo "stopped:    the $minutes minute limit was reached"
echo "transcript: $raw"
echo "rendered:   $md"
echo "worktree:   $wt (nothing was pushed)"
echo "command:    $shown"
exit "$status"
