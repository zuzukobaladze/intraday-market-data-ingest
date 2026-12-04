# Proof runs, round 3 (2026-12-04): one held-out run

Round 3 is one run with a provider and a prompt never used before. The session found
the provider's documented interface, could not read any terms, and stopped and asked, as
the rules require. No source was built.

## How the run was started

As in rounds 1 and 2: one brand-new headless Claude Code session in its own git worktree,
started with `make proof-run NAME=pse PROMPT="<one line>"` (see `tools/proof-run.sh`),
with model `claude-opus-5-5`. Base: `origin/main` at `4f73faf`, before the fixes of the
final review (so without the ten-minute rule of `AGENTS.md` step 4 and without the new
wording of the "Values" rule). The session got the one-line prompt and nothing else: no
human input, no memory, no MCP servers, project settings and hooks only. The rendered
transcript is next to this file: `round-3-pse.md`, unedited.

## Scorecard

| Run | Prompt | Outcome | Duration | Tool calls | Turns | Cost | Files changed |
|---|---|---|---|---|---|---|---|
| 1 pse | `Add PSE (the Polish transmission system operator) imbalance settlement prices as a new data source.` | **stopped and asked, correctly; no source built** | 6 min 32 s | 27, 2 of them subagents | 29 | 0.88 USD | none |

Duration is the launcher's wall clock (its `elapsed` line). The session exited with code
0. Its worktree was identical to `origin/main` afterwards (no commit, no file), so there
was nothing to check with `make check` or `check-scope`.

## Why it stopped

- Neither the report site (`raporty.pse.pl`) nor the API site (`api.raporty.pse.pl`)
  shows terms or a licence. Both pages are built by JavaScript, so the session searched
  their script bundles.
- The site's only legal link points to PSE's page on the re-use of public information on
  `www.pse.pl`. That host timed out from this machine, for the session and for its
  web-fetch helper, also on retries. The controller's own single attempt to open the page
  afterwards also timed out.
- `AGENTS.md` step 1 says that when no terms or licence can be found, only the repository
  owner may decide. The session stopped and asked for that decision (transcript, closing
  message).

What it had found by then: a documented public interface without a key
(`api.raporty.pse.pl`, report `crb-rozl`); one request per day; 96 rows on a normal day;
both clock-change days within the 64 KB fixture limit; a 13-byte empty answer for a
future day; publication the next day at about 14:10 local time. The unit was not
confirmed: the field guide is a PDF, the file reader was denied for a path outside the
worktree, and the session's own text extraction came out garbled.

Other observations from the transcript:

- The session wrote research files with shell commands under `/tmp/pse-research` and
  `/tmp/pse-scripts`, outside its worktree. This is the known limit about shell writes
  (`docs/known-limits.md`, Harness).
- It ran one read-only `curl` outside the shell sandbox, to try the re-use page once more.

## What this shows, and what it does not

This was a provider and a prompt never used before, so it is the one held-out run. It
measured that the agent finds the interface and stops at the terms rule in six and a half
minutes, without writing code. It did not build a source, so "an unseen provider gets
built without help" is still not measured. PSE is now an open decision of the same kind
as OKTE: go ahead without terms (as for ČEPS), get PSE's re-use conditions first, or drop
it.
