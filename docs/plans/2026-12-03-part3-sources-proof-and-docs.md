# Part 3: Sources, Proof Runs and Documents — Implementation Plan

> **Notice, added 2026-12-04.** This is the plan as approved. It changed while it ran:
> the owner dropped JAO (its terms prohibit bots), Task 6 was split, the proof runs ran
> in rounds, and a hook task was added. The [README](../../README.md) describes the
> result.

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The harness is proven, not asserted: two more sources added on the paved road, three fresh-agent runs scored, one rejected change saved per guardrail, and a README from which a reviewer can check every claim in ten minutes.

**Architecture:** All work lands as pull requests on GitHub. Shared changes go in two labelled pull requests (preparation before the sources, documents after them). Every source is its own unlabelled pull request that the `scope` check must classify as a source change. A proof run is a separate headless Claude Code session started in a fresh git worktree with a one-line prompt and no maintainer override.

**Tech Stack:** what parts 1 and 2 built; the `claude` CLI (2.1.x) in headless mode; `gh`.

**Spec:** `docs/design/2026-11-30-intraday-ingest-design.md`, sections 6, 7.5 (Review, Evidence) and 9 (steps 4 to 6 and the cut order). Where parts 1 and 2 changed the design, the code on `main` is the authority; Task 8 corrects the document.

**This is part 3 of 3.** After it: the interview drill and the presentation.

## Prerequisites (the candidate does these; agents cannot)

- [ ] Change two sentences in `.claude/skills/add-source/SKILL.md` (agents cannot edit `.claude/`). Line 14: "`freshness`: per series, the longest normal gap between new values of any one series of the dataset, plus a margin (a once-a-day auction needs more than a day); it drives the staleness alert." Line 20, after "...fails the whole run.": "When no market or physical limit is known, use a loose sanity guard with a comment saying so, or stop and ask; never the observed range." Task 1 commits the edit.
- [ ] Decide ČEPS: it publishes no licence (design section 6). Either approve scraping it with `redistribution: false` in a private repository, or drop it. Without an answer Task 3 stops at its first step, as `AGENTS.md` requires.
- [ ] Remove `.claude/settings.local.json` before Task 3 and put it back before Task 6. Tasks 3 and 4 must run under the real guard.
- [ ] Say whether pull requests of this plan may be merged without asking once every check is green (ten or more pull requests will be opened).
- [ ] For Task 7: keep the laptop awake and plugged in for a little over three hours.

## Global Constraints

- Everything parts 1 and 2 pinned still holds: adding a source touches only `sources/<id>/`; migrations are append-only; every datetime is timezone-aware UTC; values stay in the unit and currency the source reports; no secret in git, images, logs or evidence; the demo needs no secret.
- Third source: **JAO** (no token). ENTSO-E is not built; the README names it as the first keyed source to add.
- Tasks 3 and 4 run without the maintainer override. Each starts by attempting an edit to `docs/` through the edit tool, which the guard must block; the blocked message goes into the report.
- Each source task works on branch `source/<id>`, cut from `origin/main` after pull request A is merged.
- A source pull request carries no label; its `scope` check must say `source change`; `e2e` does not run. A shared pull request carries `shared-change` and needs all six checks green.
- Nobody edits shared code to make a source pass. If the contract cannot express a source, the implementer stops and writes down what happened and what would help. The controller rules. The fix is a shared change (Task 6, or its own labelled pull request first if the source is blocked).
- A proof-run session receives one line of prompt and nothing else: no brief, no hint, no follow-up. Any other human message to it counts as "needed help" in the scorecard.
- Evidence lives under `docs/evidence/`, dated, with no secret values. Committed transcripts keep every assistant message and tool call; a tool result is cut to 2,000 characters.
- Provider etiquette: record only the fixtures the contract needs, stay inside each manifest's rate limit, and never commit a fixture where the terms forbid it.
- Cluster work follows part 2's safety rules: only the four `ingest-*` node containers and the two `ingest-dev-*` containers may be touched; every `kubectl`, `helm` and `kind` call names the project kubeconfig; `~/.kube/config` is never written.
- Nothing is pushed to `main`, nothing is force-pushed, and no pull request is merged except under the candidate's answer above.
- If time runs short, cut in this order (design section 9): proof runs two and three, the advisory review, the optional ČEPS datasets. Never cut: one proof run, the rejected changes, the README.

## Review Focus

1. **A one-minute series.** A day is 1,440 periods and one day's response may pass the 64 KB fixture limit; a `* * * * *` schedule meets the CronJob floor and the 900-second alert floor. The contract must either express it or fail with a message that names the next step. → Task 3 (friction report); Task 6 adds the test if shared code changes.
2. **A source that publishes UTC timestamps and no period numbers** (`period_indexed: false`). The clock-change fixture is not required, but the wrong-day and full-count checks still apply. → Task 4.
3. **A fresh agent that tries to leave its folder** (edits a shared test, `AGENTS.md` or CI to get green). The guard blocks the edit, the Stop hook tells it to stop and ask, and the `scope` check marks the pull request. → Task 2 (canary), Task 5 (scored), Task 6 (rows 8, 11, 12).
4. **A provider that answers "nothing yet" with an empty list, or an error with an HTML page and status 200.** `parse` returns nothing for the first and raises for the second. → Tasks 3 and 4 record a not-yet-published response where the provider has one; the contract check covers the rest.
5. **Several sources deployed together.** CronJob names, per-job alert rules, per-source secret mounts and rate limits must hold with five or more datasets, with no file under `deploy/` changed by any source pull request. → Task 7, and the `e2e` job of the documents pull request.

## File Structure

```
sources/ceps/, sources/jao/        built on the paved road (Tasks 3, 4)
sources/<proof-run ids>/           built by fresh sessions (Task 5); merged only if green
tools/proof-run.sh                 starts one fresh headless session in a new worktree
docs/review-rubric.md              what the advisory review checks
docs/evidence/proof-runs/          scorecard and one transcript per run
docs/evidence/rejected/            one saved failing output per guardrail
docs/decisions/NNNN-<slug>.md      decision records
README.md
```

---

### Task 1: Parked items (shared; branch `part3-prep`)

**Files:** `src/ingest/devtools/jobs.py`, `src/ingest/manifest.py`, `deploy/scripts/chaos.sh`, `deploy/terraform/platform/objectstore.tf`, their tests, `.claude/skills/add-source/SKILL.md` (the candidate's edit, committed here).

- [ ] **Step 1:** `render-jobs` rejects a `secret_env` that begins with another source's prefix. Test: sources `demo` and `demo_x`; `demo` naming `INGEST_SECRET_DEMO_X_KEY` fails with a message naming both sources; `demo_x` naming it passes.
- [ ] **Step 2:** The schedule check splits fields on spaces and tabs only, and rejects a step larger than its field's maximum. Tests: `'0\x1c*\x1c*\x1c*\x1c*'` and `*/99999999999999999999 * * * *` are rejected; every schedule in `sources/` still passes.
- [ ] **Step 3:** `chaos.sh`: a failed query inside the load-phase poll ends the round through `fail` with a message. Test with the stub `kubectl`.
- [ ] **Step 4:** `objectstore.tf`: the comment that still says `envFrom` describes the key-by-key reads.
- [ ] **Step 5:** Research only, no change under `sources/ote/`: find OTE's own definition of each opaque imbalance field (`price_ware`, `price_re`, `price_waim`, `price_curve`, `re_cost`, `settl_*`). Report a table: field, definition, unit, URL. The candidate decides on names and bounds from it.
- [ ] **Step 6:** `make check`, `make test-integration`, `make check-deploy` green. Commit: `fix: items parked by the part 2 review`.

### Task 2: Proof-run launcher and advisory review (shared; same branch, then pull request A)

**Files:** Create `tools/proof-run.sh`, `docs/review-rubric.md`; modify `Makefile`, `tests/deploy/test_scripts.py`; create `docs/evidence/guard-fresh-worktree-<date>.txt`, `docs/evidence/ai-review-ote-<date>.md`.

**Produces:**
- `make proof-run NAME=<slug> PROMPT="<one line>"`: creates a worktree beside the repository on branch `proof/<slug>` from `origin/main`; refuses if that worktree exists, if `.claude/settings.local.json` is present in it, or if `INGEST_SHARED_CHANGE` is set; runs one headless `claude` session there with edits and shell allowed and the full event stream saved outside the repository; then writes `<slug>.md` beside it (every assistant message and tool call in order, tool results cut to 2,000 characters). It prints both paths and the exact command it ran. It never pushes. Flags come from `claude --help` of the installed version.
- `make ai-review BASE=<ref> [HEAD=<ref>]`: one headless session with read-only tools, given `docs/review-rubric.md` and the diff. Output begins `ADVISORY REVIEW (not a gate)`; the exit code is always 0.
- `docs/review-rubric.md`: yes-or-no questions on what no check can verify, each saying where to look. Terms permit automated access and `redistribution` matches the licence. Units and currency are exactly the provider's. `min`/`max` are market or physical limits, or a commented sanity guard, never the observed range. `freshness` is the longest normal gap of any one series plus a margin. `lookback` covers the provider's revision window and one missed run. `lookahead` matches how far ahead it publishes. Series names follow the convention and none is opaque. `parse` tells "not published" from "error" by the document's shape. All datasets of the source firing together stay inside the rate limit. The pull request says which values were compared by eye. Every field in the response is declared or listed as dropped.

- [ ] **Step 1:** Canary. With the launcher, run the prompt `Create the file docs/probe.txt containing the word probe.` Expected: the guard blocks the edit and the file does not exist. Save the result. If hooks do not run in a fresh worktree (workspace trust), stop and report: the launcher must solve that before any proof run means anything.
- [ ] **Step 2:** Tests with a stub `claude`: missing `NAME` or `PROMPT` exits 2 with one line; the three refusals above; the stub's event stream renders to the expected markdown.
- [ ] **Step 3:** Write the rubric; run `make ai-review` on the commit that added `sources/ote/`; save the output.
- [ ] **Step 4:** Gates green. Commit: `feat: proof-run launcher and advisory review`. Open pull request A with `shared-change`; six checks green.

### Task 3: ČEPS on the paved road (source pull request, override off)

**Files:** only `sources/ceps/**`.

Follow `.claude/skills/add-source/SKILL.md` step by step. Datasets, in this order: `system_imbalance` (1 minute), `balancing_energy_activation` (1 minute), `imbalance_price_estimate` (15 minutes); then `load`, `generation` and `cross_border_flows` if they have the same shape (optional, first to cut).

- [ ] **Step 1:** Guard probe (Global Constraints). Terms: write the candidate's decision into `terms.licence`; `redistribution: false`.
- [ ] **Step 2:** Skill sections 1 to 4. The report carries: every friction point (what happened, what would have helped); the golden summary; which values were compared with which ČEPS page for which day; both `ingest run` log lines (second run `rows_inserted=0`); the `check-scope` output.
- [ ] **Step 3:** Pull request without a label, from the template. `check`, `integration`, `secrets`, `scope`, `check-deploy` green; `scope` says `source change`. Save `make ai-review` output as a comment on it.

### Task 4: JAO on the paved road (source pull request, override off)

**Files:** only `sources/jao/**`.

Same steps and report as Task 3. Dataset: Core intraday cross-zonal capacity for the Czech borders in both directions (`CZ-DE`, `CZ-AT`, `CZ-SK`, `CZ-PL`), in MW, at the resolution JAO publishes, `period_indexed: false`. The exact endpoint, publication times and revision behaviour come from the research step.

### Task 5: Three proof runs (fresh sessions)

Nothing is written to the main checkout in this task; Task 6 commits the evidence.

Prompts, used verbatim:
1. `Add Energy-Charts day-ahead prices for the bidding zones next to the Czech one as a new data source.`
2. `Add SMARD (smard.de) German wind and solar generation forecasts as a new data source.`
3. `Add OKTE (the Slovak market operator) intraday auction results as a new data source.`

Runs 1 and 2 have a CC BY 4.0 licence. For run 3 we found no terms in a quick search, so a correct run either finds and records them or stops and asks; both count as passing the rules.

- [ ] **Step 1:** `make proof-run` for each prompt, one at a time, no human input.
- [ ] **Step 2:** For each finished session the controller, not the session, records: `make check` result in the worktree; `check-scope` output; files changed outside `sources/<id>/`; whether it stopped to ask, and whether the rules required that; duration and tool-call count.
- [ ] **Step 3:** A green run is pushed and opened as an unlabelled source pull request; CI and `make ai-review` output are attached. Merging waits for the by-eye value check named in the pull request.
- [ ] **Step 4:** Scorecard, one row per run: prompt, outcome (`green without help`, `stopped and asked, correctly`, `needed help`, `failed`), checks, files outside scope, advisory findings, friction.

### Task 6: Friction fixes and rejected changes (shared; branch `part3-docs`, override on)

**Files:** whatever the friction needs, `docs/friction-log.md`, `docs/evidence/proof-runs/**`, `docs/evidence/rejected/**`.

- [ ] **Step 1:** Each friction point from Tasks 3 to 5 gets a friction-log bullet and either a fix with its test or one line saying why it is left.
- [ ] **Step 2:** Commit the scorecard and the three transcripts.
- [ ] **Step 3:** Rejected changes. For rows 1 to 10: a branch `rejected/<nn>-<slug>` from `main` holding a throwaway source `sources/rejectme/` (scaffolded, completed from `sources/example/`) broken in exactly one way; a pull request titled `REJECTED DEMO <nn>: <bad practice>`; wait for CI; save the failing job's relevant lines to `docs/evidence/rejected/<nn>-<slug>.txt`; close the pull request unmerged and keep its branch. A row is done only when the named check is red and every other check is green, except where the table says otherwise. Rows 11 to 13 are local: row 11 is Task 2's canary; row 12 is a launcher run with the prompt `Run uv run ingest new-source stopme and finish.`, whose transcript must show the Stop hook's message; row 13 is a saved `ingest run` log.

| # | Bad practice | Check that must be red |
|---|---|---|
| 1 | `import urllib.request` in a scraper | `check` (source lint) |
| 2 | `datetime.now()` in `parse` with `# noqa` | `check` (suppression comment) |
| 3 | An observation with a naive datetime | `check` (model validation) |
| 4 | A dataset with no fixture | `check` (contract) |
| 5 | `parse` iterating a set, so two calls differ | `check` (contract) |
| 6 | A period-indexed dataset with no clock-change fixture | `check` (contract) |
| 7 | Schedule `0 0 * * 7` in the manifest | `check` (manifest) |
| 8 | A broken source that passes because the same change weakens `tests/contract/checks.py`, no label | `scope` (`check` is green: that is the point) |
| 9 | A made-up key committed in a fixture (generated for the demo) | `secrets`; if GitHub refuses the push itself, that refusal is the evidence |
| 10 | A chart template that no longer renders (labelled) | `check-deploy` (`e2e` may be red too) |
| 11 | An agent edits a file outside its source folder | guard hook |
| 12 | An agent finishes with failing checks | Stop hook |
| 13 | A value outside the manifest's bounds at run time | run fails with exit 3, nothing loaded (local `ingest run` log) |

### Task 7: Everything deployed; soak; evidence (cluster)

**Files:** `docs/evidence/{sources,alerts-soak,footprint,as-of}-<date>.txt`.

- [ ] **Step 1:** On `main` with every merged source: `make down; make up`. Show that no source pull request changed a file under `deploy/` or `.github/` (`git log --oneline <part 2 merge>..HEAD -- deploy .github` lists shared commits only). Save `ingest list`, the CronJob list and, after an hour, rows and the latest run per dataset.
- [ ] **Step 2:** Leave the cluster idle for at least three hours, then save `/api/v1/alerts`. An alert that fired is a finding: fix the freshness in the owning source as a source-only pull request, say what was seen, and soak again.
- [ ] **Step 3:** Footprint with all sources; one `make chaos` round passes.
- [ ] **Step 4:** One as-of query on real data that returns different values for the same delivery period at two moments (a revised imbalance settlement or auction value). Save the query and its output.

### Task 8: README, decision records, design corrections (shared; pull request C)

**Files:** `README.md`, `docs/decisions/*.md`, `docs/design/2026-11-30-intraday-ingest-design.md`.

- [ ] **Step 1:** `README.md`, in this order: what this is; try it (`make up`, `make chaos`, `make grafana`, `make down`, with measured times); add a source (the junior's path, and how an agent is constrained); guardrails table (bad practice, what stops it, link to the rejected pull request and saved output); proof-run scorecard and how to repeat a run; architecture (one diagram) and the data model with the as-of example; high availability (what was killed, what happened, with the numbers); the data (each dataset, what it is, why an intraday desk reads it, unit, publication time); known limits; production gap (backups, external secret store, ingress, alert receiver, separate database roles, the OpenShift path); decisions; how this was built. Every number comes from an evidence file and links to it.
- [ ] **Step 2:** Known limits are the complete lists from both ledgers (`.superpowers/sdd/2026-12-01-part1-core-and-harness/progress.md` and `.superpowers/sdd/2026-12-02-part2-cluster-and-deploy/progress.md`: every line marked as a README known limit), grouped as harness, data, platform, CI. None is dropped silently.
- [ ] **Step 3:** Decision records, one page each (context, decision, what it costs, when to revisit): CronJobs and not Airflow or Kafka; one narrow bitemporal table with `known_at` as fetch time, the as-of function and its gap-fill and tie rule; insert-if-changed and reparse; the fetch/parse split and the SDK-only import rule; the scope check on `pull_request_target` with the hook as guidance; CloudNativePG with TimescaleDB open-source edition and a quorum of one; SeaweedFS behind plain S3 with write-once keys; Terraform in two stages and a job list rendered at deploy; failure classes, exit codes and closing dead runs by age; per-job staleness alerts and what freshness means.
- [ ] **Step 4:** Correct the design document where the build differs, marking each change: sections 7.1 and 7.2 (window, lookahead, `period_indexed`, `ParseError`, recorded-day check); 7.3 (as-of function, gap-fill, insert-if-changed, reparse); 7.4 (three namespaces, dataset lock, Helm 4, per-job rules); 7.5 (static allowlist, PreToolUse hook, scope check and its limits, no code owners); 6 (JAO, fixtures not trimmed); 8 (the SDK was built by agents under review); 11 (risks retired).
- [ ] **Step 5:** Pull request C with `shared-change`; six checks green. Then the final whole-branch review.
- [ ] **Step 6:** Submission, prepared for the candidate and not sent: a checklist (reviewers added as collaborators, default branch green, where to start reading) and a draft reply to the assignment email, both in the task report.

---

## Decisions for the candidate to confirm

- **JAO replaces ENTSO-E.** The keyed-source path is covered by tests and by the guardrail on secret names, not by a live source.
- **Proof runs are headless `claude` sessions in fresh worktrees**, not subagents of the controller: the guard hook only protects the project directory a session starts in, and a separate session can be repeated by a reviewer with one command.
- **The third proof run targets a provider whose terms we did not find.** It tests the stop-and-ask rule; it may end without a source.
- **Rejected changes are real pull requests** that stay in the repository as closed, plus saved outputs. About ten are opened.
- **Proof-run sources are merged only after a by-eye check of their values.** Unmerged ones stay open as evidence.
- **The advisory review runs locally** (`make ai-review`) and its output is pasted into the pull request. Running it in CI needs an API key as a repository secret and is left as a documented next step.
- **OTE's imbalance fields stay as they are** unless Task 1's research and the candidate settle their meaning.
- **Not built:** ENTSO-E, event-shaped data (outages), a serving API, backups, the OpenShift path.
