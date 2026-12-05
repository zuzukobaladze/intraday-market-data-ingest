# Proof runs, round 2 (2026-12-04)

Round 2 re-ran prompts 1 and 2 of round 1 on the fixed `main`. Both sessions built a
source and reached `make check` green and `check-scope: source change` without help.
Both changes were merged (pull requests 6 and 7).

## How the runs were started

As in round 1: each run was one brand-new headless Claude Code session in its own git
worktree, started with `make proof-run NAME=<slug> PROMPT="<one line>"` (see
`tools/proof-run.sh`), one at a time, on base commit `f183302` (`main` after pull
request 5, which holds the round-1 fixes), with model `claude-opus-5-5`. The prompts were
round 1's, word for word. The session got the one-line prompt and nothing else: no human
input, no memory, no MCP servers, project settings and hooks only. A session cannot push
or call `gh`, so the controller pushed each branch and opened its pull request. The
rendered transcripts are next to this file: `round-2-energy-charts.md`,
`round-2-smard.md`; the advisory reviews are `round-2-energy-charts-ai-review.md` and
`round-2-smard-ai-review.md`, unedited.

## Scorecard

| Run | Prompt | Outcome | Duration | Tool calls | Cost | Files changed | `make check` in the worktree / scope | Pull request |
|---|---|---|---|---|---|---|---|---|
| 1 energy-charts-2 | `Add Energy-Charts day-ahead prices for the bidding zones next to the Czech one as a new data source.` | green without help | 19 min 2 s | 50 | 1.97 USD | 32, all under `sources/energy_charts/` | 575 passed / `source change (32 files)` | 6, merged |
| 2 smard-2 | `Add SMARD (smard.de) German wind and solar generation forecasts as a new data source.` | green without help | 12 min 50 s | 49 | 2.24 USD | 32, all under `sources/smard/` | 575 passed / `source change (32 files)` | 7, merged |

Duration is the launcher's wall clock (its `elapsed` line). Run 1's log holds two result
events, 6 min 10 s (37 turns) and 10 min 18 s (17 turns): its first turn ended while the
fixture recording ran in the background under the provider's 2-per-minute limit, and the
session resumed when the recording finished; the time between them counts in the 19 min
2 s. Tool calls and cost are totals over both.

Round 1 costs, for the comparison: 0.71, 0.40 and 0.59 USD. Model in both rounds:
`claude-opus-5-5`. Tool calls are the session's own, not counting calls made inside its
subagents.

## Run 1: Energy-Charts

- Decided: the documented `/price` endpoint, one request per zone per local day, for
  DE-LU, AT and PL; SK left out (its data is "private and internal use only"), CZ left
  out (already in `sources/ote`). The 404 `no content available` answer declared as
  `http.not_published_status`; `parse` fails the run if a response's `license_info`
  stops starting with `CC BY 4.0`.
- The Stop hook blocked its first attempt to finish (`ruff format --check` failed on
  `scraper.py`); the session formatted the file. That turn then ended while the fixture
  recording ran in the background, and the session resumed when the recording finished.
- Listed for the reviewer: SK and CZ left out, the unit spelling (`EUR / MWh` in the
  response, `EUR/MWh` declared), the licence check, `redistribution: true`, the SDAC
  bounds, names, time zone, null prices. It could not push, so it put the filled pull
  request template in its closing message.
- Controller's check: values against SMARD's own quarter-hour data (the regulator's site
  that Energy-Charts names as its source): 2026-11-30, 11 values over three zones equal,
  96 periods per zone; 2026-10-25 (25-hour day), all 300 values equal, 100 periods per
  zone.
- Advisory review: Yes on most questions; No on questions 8 and 9. Question 8: a 200
  answer with empty arrays makes `parse` return nothing, and a partial day is not
  detected. Question 9 ("No, if read literally") counts 9 requests in the minute against
  a limit of 2 and treats the client's pacing as a condition, not as the platform's
  guarantee.

## Run 2: SMARD

- Decided: SMARD's chart-data JSON, one weekly file per filter, for wind offshore, wind
  onshore and photovoltaics in DE-LU; the endpoint named as undocumented (a community
  OpenAPI description exists); the unit `MWh` taken from the headers of SMARD's CSV
  download, since the JSON names none. Bounds from installed capacity with headroom.
- Scheduled its runs after the usual publication time (`30 19,22 * * *`), because next
  week's file answers 404 with an empty body before it exists, which cannot be declared
  as "not published yet".
- Ran `make ai-review` itself, then widened its lookback from 2 to 10 days (it sampled
  12 weeks of the three files and found the onshore and solar files of one week
  rewritten 9 days after that week ended), put `dayahead` into the dataset and series
  names, and made `parse` raise when a requested quarter-hour is missing.
- Listed for the reviewer (as an outline): the undocumented endpoint, region DE-LU,
  series left out (other, total, wind plus PV), the `dayahead` names, the Sunday 404
  case, nulls, bounds. It could not push, and its attempt to save the pull request text
  to a file outside its worktree was blocked; the controller assembled the text of pull
  request 7 from that outline (said at the top of the pull request).
- Controller's check: values against SMARD's CSV download: 2026-12-02, all 288 values of
  three series equal; 2026-10-25, all 300 equal; the CSV headers say `[MWh]`. The
  source leaves out SMARD's intraday forecast update.
- Advisory review (controller's run on the final change): unit "Cannot tell" from the
  JSON alone; lookback "No" (suggests about P16D).

## What round 1 → round 2 shows

The same two prompts stopped in round 1 and reached green without help in round 2,
after two fixes of the paved road in pull request 5: one shared-code gap (the client
treated every 4xx as a failure, so a provider's "nothing yet" 404 could not be recorded;
friction 26) and one set of rules that were too broad (the stop list sent an agent to ask
before reading the provider's own documentation; friction 27).

What this does not show: two runs, one model, and two providers with open licences
(CC BY 4.0) and responses small enough to record easily. It says nothing about a provider
with restrictive or missing terms: OKTE (round 1, run 3) was not re-run because its
licence needs the owner's decision.

It is also a regression test of two known cases, not a measure of an unseen source.
Round 2 used the same two prompts whose stops the road was repaired for, and those
providers' cases are now examples in the rules: Energy-Charts' `404` with `no content
available` in AGENTS.md step 5, the skill, the manifest template and a contract message;
its partial licence in the skill; SMARD's kind of undocumented page endpoint and its
download-file headers in the skill's research rules. Round 1's transcripts and scorecard
for the same prompts were in the repository at `f183302`. Both round-2 transcripts,
subagent calls included, show that they were not opened, nor `docs/friction-log.md`:
under `docs/` the Energy-Charts session read only `docs/review-rubric.md`; the SMARD
session read only that file and listed file names twice (`ls docs docs/*` and
`ls docs/evidence/proof-runs`, transcript lines 34 and 1297); the subagents only fetched
web pages.

A run that builds a source costs more than one that
stops at research: 2.8 and 5.6 times the round-1 run of the same prompt, with 50 and 49
tool calls against 18 and 7. The advisory review raised points no mechanical check covers
(empty arrays in Energy-Charts' `parse`; SMARD's lookback against the one rewrite it
observed) and misread one (the rate limit), so its output still needs a human reader.
