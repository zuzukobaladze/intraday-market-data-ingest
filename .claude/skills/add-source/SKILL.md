---
name: add-source
description: Use when adding a new public data source (a market operator, exchange or transparency platform) to sources/. Covers research, scaffold, manifest, fixtures, parse, golden check and the pull request.
---

# Add a source

Edit only `sources/<id>/`. Read `AGENTS.md` first; `sources/example/` is the reference.

## 1. Research (before any code)

- Find the provider's terms of use and licence; note the URL. Stop and ask the human if they forbid automated access, or if you can find no terms or licence at all. A licence that permits reuse without mentioning automated access (for example CC BY 4.0) is fine: record it in the manifest and set `terms.redistribution` from it (false when in doubt).
- Find out the time convention: UTC timestamps, local time with offset, or local date plus a period number. Period numbers mean `period_indexed: true` and `period_start_utc`; the zone sets `timezone`.
- Find out when data is published (daily at a fixed hour, or continuously) and whether it covers the future. These set `schedule`, `lookback`, `lookahead` and `freshness`; write down why for the pull request. `lookback`: at least as long as the source keeps revising a value, and long enough to cover a missed run. `lookahead`: as far ahead as the source publishes (zero for measurements, a day or two for auctions and forecasts). `freshness`: normal publication interval plus a margin; it drives the staleness alert.
- Note the unit and currency of each series exactly as the source states them. Name series: `area` is the zone code as the market uses it (`CZ`, `DE-LU`); `variable` snake_case, standalone, without area or unit (`dayahead_price`, `ida1_volume`); `unit` as reported (`EUR/MWh`, `MW`).

## 2. Build

1. `uv run ingest new-source <id>`. It prints the next steps.
2. Fill `source.yaml`; replace every `CHANGE-ME` and rename the dataset (in `scraper.py` `DATASETS` too). Set `period_indexed` to true or false (required). Declare provisional `series` if units or fields are clear only from a response; you finish them after step 4. `min`/`max` are market or physical limits (e.g. the harmonised clearing price limits), not the observed range `golden` prints: one value outside them fails the whole run.
3. Write `fetch` using only the supplied `client`. One response under 64 KB: request one day or one area at a time, at least one request per local day for a period-indexed dataset (per request kind, if `fetch` makes several: `normal`, `normal-2`, ...), and, when the schedule is `*/N` or one minute per hour, few enough to finish within `rate_limit_per_minute` before the next scheduled run (a contract check runs `fetch` over one scheduled window).
4. Record: `uv run ingest record <id> <dataset> --date YYYY-MM-DD --name normal`. A fetch that makes several requests per day writes `normal`, `normal-2`, `normal-3`. If period-indexed, also a clock-change day (last Sunday of March or October), `--name clock-change`. If the source answers "not published yet" for a future day, record that too, with its own name. Now finish `series` from what was recorded.
5. Write `parse`: pure, bytes in, observations out, values as `float`, delivery times aware. First check the response is the document you expect (root element, header line). A "not published yet" response makes `parse` return nothing (an empty run is normal); an error document, an empty body or an HTML error page makes it raise `ParseError`, so a failure is never mistaken for an empty run.
6. `uv run ingest golden <id> <dataset>`.

## 3. Check by eye (no test can do this)

Open the provider's website for the recorded day. Compare two or three values and the period counts with the golden summary (the full count for that day at the dataset's resolution: 96, or 92/100 on clock-change days, for 15 minutes; 24, or 23/25, for hourly). A parser can be deterministic and wrong.

## 4. Finish

`make check` must pass. Run `uv run ingest run <id> <dataset>` twice (needs `make db` and `uv run ingest migrate`): the second run must log `rows_inserted=0`, unless the provider published new values in between; paste both log lines into the pull request. `uv run ingest check-scope --base origin/main` must say `source change` (`--base` takes any ref or commit, e.g. the commit you started from; without `--head` it also counts uncommitted and untracked files). Then open a pull request using `.github/pull_request_template.md`: terms link, schedule reasoning, which values you compared and for which day.

## Stop and ask the human when

- the terms forbid automated access, or you can find no terms or licence at all;
- the data needs a login, key or payment;
- the provider does not state the unit of a series (do not guess from the numbers);
- no clock-change day can be recorded from the provider (for a period-indexed dataset);
- a check fails and the only fix you see is outside `sources/<id>/`, or in a test, another source's fixture, CI or config;
- the contract (SDK, manifest fields) cannot express the source.

Never edit shared code or weaken a check to get green. Say what you tried and the message.

## Messages you will meet

- `still contains CHANGE-ME or the dataset id change_me`: manifest or `DATASETS` key not finished.
- `has no fixture. Run: ingest record ...`: record one.
- `over the 65536 byte limit`: record a narrower request.
- `parse gave different results ... on two calls`: parse is not pure; remove clock, randomness, set or dict ordering.
- `clock-change day (23 or 25 hours ...)`: record the clock-change fixture.
- `parse returned observations on <date>, but this fixture was recorded for <day>`: wrong-day fixture, or wrong time-zone or clock-change handling; use `period_start_utc`.
- `parse output for fixture '<name>' differs from ...`: the golden file is stale or parse is wrong; fix parse, or if the change is intended run `ingest golden <id> <dataset> --name <name>` and re-check by eye.
- A `lint-sources` violation with a line number: an import or call outside the allowlist, a symlink, or `period_start_utc` without `period_indexed: true`.
- `suppression comment ... is not allowed in a source`: remove the `noqa` / `type: ignore`; fix what the check reported.
- ruff `TID251` or `DTZ`: banned network or clock call, or a naive datetime; use the client, the window, `period_start_utc`.
- `parse returned 0 observations for an empty body` (or `raised ...`): check the document shape first and raise `ParseError`.
- `fetch made N request(s) for a window that touches M local days` or `... longer than the ... between runs`: request every local day; fewer requests, a shorter window or a slower schedule.
- `YAML reads NO, ON, YES and OFF as true/false`: quote the value in `source.yaml`.

Commands quoted in tool messages omit `uv run`; add it.
