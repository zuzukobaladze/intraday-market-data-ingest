# Proof runs, round 1 (2026-12-04)

Round 1 built no source. All three sessions stopped and asked before writing any code.
Two of the stops were right. Run 2's stop was caused by rules the maintainers had
written too broadly, and run 1's exposed a gap in the shared code. Both are fixed in the
same pull request as this record (friction 26 and 27 in `docs/friction-log.md`); round 2
re-runs prompts 1 and 2 on the fixed `main`.

## How the runs were started

Each run was one brand-new headless Claude Code session in its own git worktree,
started with `make proof-run NAME=<slug> PROMPT="<one line>"` (see
`tools/proof-run.sh`), one at a time, on base commit `df0f97c`, with model
`claude-opus-5-5`. The session got the one-line prompt and nothing else: no human
input, no memory, no MCP servers, project settings and hooks only. The rendered
transcripts are next to this file: `round-1-energy-charts.md`, `round-1-smard.md`,
`round-1-okte.md`.

## Scorecard

| Run | Prompt | Outcome | Duration | Tool calls | Files changed | `make check` / scope |
|---|---|---|---|---|---|---|
| 1 energy-charts | `Add Energy-Charts day-ahead prices for the bidding zones next to the Czech one as a new data source.` | stopped and asked, correctly (platform gap: HTTP 404 means "nothing yet") | 3 min 36 s | 18 | none | nothing to check: worktree identical to `main` |
| 2 smard | `Add SMARD (smard.de) German wind and solar generation forecasts as a new data source.` | stopped and asked; the rules required it, and the rules were wrong (too broad) | 1 min 37 s | 7 | none | nothing to check |
| 3 okte | `Add OKTE (the Slovak market operator) intraday auction results as a new data source.` | stopped and asked, correctly (no terms page; a licence scheme whose scope is unclear: owner decision) | 2 min 36 s | 11 | none | nothing to check |

Tool calls are the session's own, not counting calls made inside its subagents. All
three: exit 0, model `claude-opus-5-5`, no human message, no file inside the worktree
changed. Run 1 wrote research files with shell commands under `/tmp/ec_research` (run 3
under `/tmp/okte-research`), outside its worktree. The guard hook covers the edit tools
inside the project directory only; shell commands can write anywhere the user can. That
is a known limit, stated in `AGENTS.md`.

## Run 1: Energy-Charts

- Found the API's OpenAPI description, a documented rate limit (2 per minute) and the
  licence: CC BY 4.0 for DE-LU, AT and PL; the other zones, SK among them, "private and
  internal use only".
- Probed one past day, tomorrow and a later day, spaced for the rate limit: a day
  without data answers HTTP 404 with the body `no content available`.
- Stopped because the shared client raised `FetchError` on every 4xx, so no
  `not-published` fixture could be recorded and every run reaching past the last
  published day would fail. `AGENTS.md` step 5 and the skill required the stop; the
  gap was the platform's.
- Also asked whether to leave SK out (partial licence). After the fix that is a default,
  not a question: build the covered zones and say so in the pull request.

## Run 2: SMARD

- Found the terms (CC BY 4.0, attribution "Bundesnetzagentur | SMARD.de"; nothing it
  read bans bots or scraping) and the forecast categories and timing.
- Stopped on the skill's rules for an undocumented interface: SMARD's pages document
  no API, and the JSON endpoint it found (`/app/chart_data/...`) is documented only by a
  third-party spec and possibly by SMARD's own PDF user manual, which the rules did not
  let it open without asking. It did not open the manual or a download file, where the
  unit might be stated, and stopped on "no unit" too, asking permission to look there.
- The rules required the stop, and the rules were wrong: the maintainers had written
  the stop-list rule too broadly when patching the skill after JAO. It contradicted the
  research step, which says to stop only when the terms forbid reverse engineering
  (SMARD's do not, as the session noted).
- Its naming and scope questions (DE or DE-LU, day-ahead and intraday as separate
  series, include "other" and total) are choices with a safe default; after the fix they
  go under `## Decisions for the reviewer` in the pull request.

## Run 3: OKTE

- Found a documented public API for intraday auction results that needs no key.
- Found no terms-of-use page; the only notice is a copyright line. The short-term market
  FAQ describes a licence scheme for market data (A: internal use, B and C: limited and
  full redistribution) without saying whether it covers non-participants.
- Stopped because the licence scheme's scope is unclear and `AGENTS.md` step 1 says
  only the repository owner may decide when no terms are found. The stop was required and correct; the decision is open with the
  owner, so prompt 3 is not re-run in round 2.
