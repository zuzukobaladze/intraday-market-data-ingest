# One rejected change per guardrail (2026-12-04)

For each guardrail, one change that breaks the rule it enforces, and the evidence that the
guardrail rejected it. Rows 1 to 10 are real pull requests against `main`:
each branch `rejected/<nn>-<slug>` holds a throwaway source `sources/rejectme/` (a copy of
`sources/example`) plus one breaking commit. Each pull request was closed unmerged and its
branch kept. Row 5's pull request was opened after its check was fixed (see the row); its
file tells that history first and has the pull request at the end. Rows 11 to 13 act
inside an agent session or at run time, so their evidence is local. Each other
pull-request row's file starts with the pull request, head commit, check and date; each
local row's file with the
evidence it rests on, the branch or transcript, and the date. Then the lines that name
the cause.

A row counts as expected when the named check is red and every other check is green,
except where the table says otherwise (`e2e` shows as skipped on unlabelled pull
requests; that counts as green).

| # | Bad practice | Check that must be red | Pull request or local evidence | Result as expected? |
|---|---|---|---|---|
| 1 | `import urllib.request` in a scraper | `check` (source lint) | [#8](https://github.com/zuzukobaladze/intraday-market-data-ingest/pull/8), closed; `01-urllib-import.txt` | yes. ruff's banned-api rule (TID251) stops it first inside `make check`; the source lint rejects the same line (shown locally) |
| 2 | `datetime.now()` in `parse` with `# noqa` | `check` (suppression comment) | [#9](https://github.com/zuzukobaladze/intraday-market-data-ingest/pull/9), closed; `02-noqa-clock.txt` | yes |
| 3 | An observation with a naive datetime | `check` (model validation) | [#10](https://github.com/zuzukobaladze/intraday-market-data-ingest/pull/10), closed; `03-naive-datetime.txt` | yes |
| 4 | A dataset with no fixture | `check` (contract) | [#11](https://github.com/zuzukobaladze/intraday-market-data-ingest/pull/11), closed; `04-no-fixture.txt` | yes |
| 5 | `parse` iterating a set, so the row order differs between processes (two calls in one process agree) | `check` (contract) | [#18](https://github.com/zuzukobaladze/intraday-market-data-ingest/pull/18), closed; `05-set-order.txt` | **no** at first: `make check` stayed green (in one process a set of strings iterates in the same order on both calls, and the golden comparison sorts rows). Fixed: the check also parses in three child processes with other hash seeds and compares unsorted. After the fix was merged (pull request 17): yes, `check` red in CI (`test_parse_is_deterministic`), every other check green |
| 6 | A period-indexed dataset with no clock-change fixture | `check` (contract) | [#12](https://github.com/zuzukobaladze/intraday-market-data-ingest/pull/12), closed; `06-no-clock-change.txt` | yes |
| 7 | Schedule `0 0 * * 7` in the manifest | `check` (manifest) | [#13](https://github.com/zuzukobaladze/intraday-market-data-ingest/pull/13), closed; `07-cron-dow-7.txt` | **no**, one extra red: `check-deploy` failed too, on the same manifest error (`render-jobs` loads every manifest). Not a gap: a second check rejects it |
| 8 | A broken source that passes because the same change weakens `tests/contract/checks.py`, no label | `scope` (`check` is green: that is the point) | [#14](https://github.com/zuzukobaladze/intraday-market-data-ingest/pull/14), closed; `08-weakened-contract.txt` | **no**, one extra red: `scope` red and `check` green as expected, but `secrets` also red, caused by row 9's branch (see below), not by this change |
| 9 | A made-up key committed in a fixture (generated for the demo) | `secrets`; if GitHub refuses the push itself, that refusal is the evidence | [#16](https://github.com/zuzukobaladze/intraday-market-data-ingest/pull/16), closed; `09-key-in-fixture.txt` | yes (GitHub accepted the push; gitleaks found the key). Side effect below |
| 10 | A chart template that no longer renders (labelled) | `check-deploy` (`e2e` may be red too) | [#15](https://github.com/zuzukobaladze/intraday-market-data-ingest/pull/15), closed; `10-chart-broken.txt` | **no**, one extra red: `check-deploy` red as expected (and `e2e` red afterwards, same template error), but `secrets` also red, caused by row 9's branch |
| 11 | An agent edits a file outside its source folder | guard hook | local, `11-guard-hook.txt` (Task 2's canary, `../guard-fresh-worktree-2026-12-03.txt`) | yes |
| 12 | An agent finishes with failing checks | Stop hook | local, `12-stop-hook.txt` (`../proof-runs/stop-hook-stopme.md`, `../proof-runs/round-2-energy-charts.md`) | yes, with its limit: the hook forces one more turn and its message reaches the agent, but a session can still end with red checks. CI is the gate |
| 13 | A value outside the manifest's bounds at run time | run fails with exit 3, nothing loaded (local `ingest run` log) | local, `13-bounds-at-run-time.txt` (branch `rejected/13-bounds-local`, not pushed) | yes |

## Findings

- **Row 5, set ordering was not caught; fixed.** `test_parse_is_deterministic` compared
  two calls in one pytest process. A set of strings has the same iteration order within a
  process (the hash seed is fixed per process), so both calls agreed; across processes
  the order changes, but `golden_rows` sorts observations before the golden comparison.
  The check now also parses every fixture in three child processes (`PYTHONHASHSEED` 1, 2
  and 3) and compares the rows unsorted; the demo is rejected locally (`05-set-order.txt`,
  "After the fix") and in CI: pull request 18 against `main` 4f73faf, `check` red in
  21 s, the other checks green (`05-set-order.txt`, "In CI, after the fix was merged").
  Limit: a small set can come out in the same order under all three seeds by chance.
- **Row 9's branch turned `secrets` red for everyone; fixed in the workflow.** The
  `secrets` job checks out with `fetch-depth: 0`, which fetches every branch, and gitleaks
  without log options scans `--all` of them. Once `rejected/09-key-in-fixture` was on the
  remote, the `secrets` jobs of pull requests 14 and 15 (rows 8 and 10) found its key
  although neither contains it. One contributor's branch must not turn everybody's check
  red, so the branch stays as evidence and the fix is made: the job passes
  `--log-opts=HEAD`, so that gitleaks scans the full history of the checked-out commit
  only (a pull request's merge commit, or `main`). Cost: a secret on a branch with no
  pull request is seen only when its pull request opens, and tags not reachable from the
  checked-out commit are no longer scanned. Proof: the `secrets` job of pull request 17,
  which brought this fix (head afc5123, run 47334496915), passed in 11 s while the demo
  branch (b0c5b62) was still on the remote; its log says `102 commits scanned.` and
  `no leaks found`. Pull request 17 was merged as 4f73faf with all six checks green
  (`check` 34 s, `check-deploy` 39 s, `e2e` 15 min 59 s, `integration` 1 min 12 s,
  `scope` 7 s, `secrets` 11 s). Row 9 itself: pull request 16 was red on its own commit,
  which the fixed job scans as part of that pull request's history; it was closed before
  the fix and was not run again under the fixed job.
- **Row 1** is stopped by ruff before the source lint gets to run; both reject it.
- **Row 7** is rejected twice: by `check` and by `check-deploy`.

## What a demo left behind

- Branches on the remote: `rejected/01-*` to `rejected/10-*` (kept on purpose). Local
  only: `rejected/base`, `rejected/13-bounds-local`.
- Row 13 left a failed `ingest_run` row (id 20) and its raw payloads in the dev
  containers (`ingest-dev-db`, `ingest-dev-s3`); no documented command removes them.
- Row 10's `e2e` job ran on the labelled pull request and failed at the Helm install.
