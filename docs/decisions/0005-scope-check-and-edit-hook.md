# 5. The scope check on `pull_request_target`, with the hook as guidance

## Context

The cheapest way for an agent to get a failing check green is to change the check. A
source change must therefore touch only `sources/<id>/`, and that must be judged by
something the change cannot edit. Agents also need to be stopped early, inside the
session, before they spend effort on a change that will be rejected.

Alternatives:

- **The scope job on plain `pull_request`.** Rejected: it would run the checker and the
  workflow from the pull request itself, so a pull request could edit its own judge
  (header comment of `scope.yml`).
- **Deny rules in `.claude/settings.json`** with a local override for shared work, as
  the part 1 plan (Task 10) had it. Replaced by the hook before it shipped; the reason
  is recorded in the build notes, which are not in the repository.
- **Code owners.** The design named them; they were not added. No file in the
  repository records a reason.

## Decision

**The gate:** [`.github/workflows/scope.yml`](../../.github/workflows/scope.yml) runs on
`pull_request_target`, so the workflow and the checker come from the base branch. It
checks out the base, fetches the pull request's commits, and runs
[`src/ingest/devtools/scope.py`](../../src/ingest/devtools/scope.py) with the system
Python: standard library only, no install, no pull-request code executed, token
`contents: read`. The checker lists changed paths with `git diff --no-renames`, so a
file moved out of shared code counts on both sides. It says `source` only when every
path is under one `sources/<id>/`. Anything else fails unless the pull request carries
the label `shared-change`. The same label starts the `e2e` job in
[`deploy.yml`](../../.github/workflows/deploy.yml). Locally,
`uv run ingest check-scope --base origin/main` gives the same answer and also counts
uncommitted and untracked files.

**The guidance:** a PreToolUse hook,
[`.claude/hooks/guard_paths.py`](../../.claude/hooks/guard_paths.py), registered in
[`.claude/settings.json`](../../.claude/settings.json) for the Edit, Write and
NotebookEdit tools. It blocks an edit outside `sources/<id>/` with a message that says
what to do instead. It allows paths that git ignores, except anything under `.claude/`.
A maintainer starts a session with `INGEST_SHARED_CHANGE=1` for shared work; the hook
checks that first and then allows every path. A Stop hook
([`check_before_stop.py`](../../.claude/hooks/check_before_stop.py)) runs `make check`
once when a session tries to end with uncommitted work.

Evidence: [rejected row 8](../evidence/rejected/08-weakened-contract.txt) (a pull
request that weakens a contract test: `check` green, `scope` red);
[row 11](../evidence/rejected/11-guard-hook.txt) (the hook blocking an edit);
[the canary](../evidence/guard-fresh-worktree-2026-12-03.md) (the hook active in a
brand-new worktree).

## What it costs

- `scope` always reports. It blocks a merge only if the repository makes it a required
  status check, which depends on the hosting plan, or when a reviewer looks at it.
- The `shared-change` label alone turns `scope` green, and nothing checks who added it.
  Anyone with triage or write access can, and so can an agent with a `gh` login (only
  proof runs deny `gh`, [`tools/proof-run.sh`](../../tools/proof-run.sh)). "For
  maintainers only" is prose in `AGENTS.md`.
- The label is a standing approval: later pushes to a labelled pull request run `e2e`
  without a new review.
- The hook sees only the edit tools; a shell command can write any file, and two proof
  sessions did. With the override on, it allows every path, `.claude/` included. It
  also allows git-ignored paths and paths outside the project directory, and fails open
  on malformed input. The Stop hook blocks only once per turn. CI is the gate
  ([known limits](../known-limits.md), Harness, CI).

## When to revisit

- **Open owner decision:** whether the hook should always block `.claude/`, also with
  the override on (README, Open decisions).
- The repository moves to a plan or host where `scope` can be a required check: make it
  one.
- More than one maintainer: add code owners for `src/`, `tests/`, `deploy/`, `.github/`
  and `.claude/`.
