---
name: add-source
description: Use when adding a new public data source (a market operator, exchange or transparency platform) to sources/. Covers research, scaffold, manifest, fixtures, parse, golden check and the pull request.
---

# Add a source

Edit only `sources/<id>/`. Read `AGENTS.md` first; `sources/example/` is the reference.

## 1. Research (before any code)

- Find the provider's terms of use and licence; note the URL. Stop and ask the human if they forbid automated access, or if you can find no terms or licence at all. General terms that prohibit bots, scraping or automated collection on all the provider's systems count as forbidding, even when an open API answers without a key: stop and ask. A licence that permits reuse without mentioning automated access (for example CC BY 4.0) is fine: record it in the manifest and set `terms.redistribution` from it (false when in doubt). No terms page at all: only the repository owner may decide; if they say go, `terms.url` is the page where you looked and `terms.licence` says that none was found and whose decision it was (with the date).
- Use the provider's documented interface. If the only documentation is a file (PDF, docx), ask before downloading it, and check what a link serves before opening it (`curl -sI <url>`): a URL without an extension can still be a file. If the terms prohibit reverse engineering, do not dig an undocumented endpoint out of the website's code: stop and ask.
- Find out the time convention: UTC timestamps, local time with offset, or local date plus a period number. Period numbers mean `period_indexed: true` and `period_start_utc`; the zone sets `timezone`.
- Find out when data is published (daily at a fixed hour, or continuously) and whether it covers the future. These set `schedule`, `lookback`, `lookahead` and `freshness`; write down why for the pull request. `lookback`: at least as long as the source keeps revising a value, and long enough to cover a missed run; if the provider states nothing about revisions, cover at least a missed run and say in a comment that revisions are unknown. `lookahead`: as far ahead as the source publishes (zero for measurements, a day or two for auctions and forecasts). `freshness`: per series, the longest normal gap between new values of any one series of the dataset, plus a margin (a once-a-day auction needs more than a day); it drives the staleness alert. The alert measures when we learned a value, so the gap is the publication interval plus the provider's delay plus the schedule interval.
- `rate_limit_per_minute`: the provider's stated limit; if it states none, choose a conservative one and say so in a comment.
- Note the unit and currency of each series exactly as the source states them. Name series: `area` is the bidding-zone code as the market uses it (`CZ`, `DE-LU`), the bidding-zone code and not the provider's label for it (a hub called `DE` is the `DE-LU` zone); a cross-border quantity is `FROM>TO` (`CZ>DE-LU`, `DE-LU>CZ`). `variable` snake_case, standalone, without area or unit (`dayahead_price`, `ida1_volume`); `unit` as reported (`EUR/MWh`, `MW`). Successive runs or vintages of a product that replace each other (auction 1, 2, 3; capacity runs a to e) are separate series; revisions of the same run are the same series. Dataset and series ids say what the data is (power in MW or energy in MWh, price, volume) and are permanent once loaded: ask if unsure.

## 2. Build

1. `uv run ingest new-source <id>`. It prints the next steps.
2. Fill `source.yaml`; replace every `CHANGE-ME` and rename the dataset (in `scraper.py` `DATASETS` too). Set `period_indexed` to true or false (required). Declare provisional `series` if units or fields are clear only from a response; you finish them after step 4. `min`/`max` are market or physical limits (e.g. the harmonised clearing price limits), not the observed range `golden` prints: one value outside them fails the whole run. When no market or physical limit is known, use a loose sanity guard with a comment saying so, or stop and ask; never the observed range. A quantity with no upper limit by definition (an imbalance or settlement price, any cost divided by a volume) gets a loose guard chosen from what the quantity is, far beyond anything its definition makes plausible, and the comment says what the quantity is and why it has no limit; a physical quantity gets a physical limit (a capacity, a peak load).
3. Write `fetch` using only the supplied `client`. One response under 64 KB: request one day or one area at a time. `ingest record` always calls `fetch` for one whole local day; if a day is larger than 64 KB, split it inside `fetch` by local time range (fixed local slots, never a fixed number of hours, so that 23- and 25-hour days still work); each request becomes a fixture `normal`, `normal-2`, .... At least one request per local day for a period-indexed dataset (per request kind, if `fetch` makes several), and, when the schedule is `*/N` or one minute per hour, few enough to finish within `rate_limit_per_minute` before the next scheduled run (a contract check runs `fetch` over one scheduled window).
4. Record: `uv run ingest record <id> <dataset> --date YYYY-MM-DD --name normal`. A fetch that makes several requests per day writes `normal`, `normal-2`, `normal-3`. For every dataset, also record a future day, `--name not-published`: every run whose window reaches past the latest published period gets that answer, so it must be shown to parse to nothing (a split day writes one fixture per request: `not-published`, `not-published-2`, ...). The contract rejects a `not-published` fixture recorded for a day before the day it was fetched. If no future day gets a successful empty answer (the provider answers with an error, or with values), stop and ask. If period-indexed, or if `fetch` makes several requests per day, also record a clock-change day (last Sunday of March or October), `--name clock-change`. Now finish `series` from what was recorded.
5. Write `parse`: pure, bytes in, observations out, values as `float`, delivery times aware. First check the response is the document you expect (root element, header line). A "not published yet" response makes `parse` return nothing (an empty run is normal): recognise its exact shape; an error document, an empty body or an HTML error page makes it raise `ParseError`, so a failure is never mistaken for an empty run. A period the provider has not published yet is emitted as nothing. A published period whose value the source did not really report (a placeholder such as 0 or -999 that the provider does not define) is emitted as `None` with a comment saying why; never stored as a value (validation skips bounds for `None`). Nothing in a response is dropped silently: each field is used, checked or named as unused in a comment. With `defusedxml`, do not annotate with `defusedxml.ElementTree.Element` (it does not exist there and `xml.etree` is banned): leave element types unannotated or turn elements into plain values first.
6. `uv run ingest golden <id> <dataset>`. It prints per fixture, and for a day split over requests a per-day total, `N of M periods` per series with the number of nulls (`96 of 96 periods, 35 null`) and any period that came twice.

## 3. Check by eye (no test can do this)

Open the provider's website for the recorded day. Compare two or three values and the period counts with the golden summary (the full count for that day at the dataset's resolution: 96, or 92/100 on clock-change days, for 15 minutes; 24, or 23/25, for hourly; 1,440, or 1,380/1,500, for one minute). A chart page may need a real browser; the page's own data requests or downloads are what to compare against. A parser can be deterministic and wrong.

## 4. Finish

`make check` must pass. Run `make run-dev SOURCE=<id> DATASET=<dataset>` twice (needs `make db s3`; it runs `ingest migrate` and `ingest run` against the dev containers): the second run must log `rows_inserted=0`, unless the provider published new values in between; paste both log lines into the pull request. `uv run ingest check-scope --base origin/main` must say `source change` (`--base` takes any ref or commit, e.g. the commit you started from; without `--head` it also counts uncommitted and untracked files). Read `docs/review-rubric.md`: it is what a reviewer will ask; `make ai-review BASE=origin/main` runs an advisory model review against it (never a gate). Then open a pull request using `.github/pull_request_template.md`: terms link, schedule reasoning, which values you compared and for which day.

## Stop and ask the human when

- the terms forbid automated access (general terms that ban bots or scraping count, even when an open API answers), or you can find no terms or licence at all;
- the only documentation is a file to download, or the endpoint can be found only by reading the website's code;
- the data needs a login, key or payment;
- the provider does not state the unit of a series (do not guess from the numbers);
- no clock-change day can be recorded from the provider (for a period-indexed dataset, or one whose `fetch` makes several requests per day);
- no request gives a "not published yet" answer (never invent an exemption);
- you are unsure of a series name (a border, a run): ids are permanent once loaded;
- a check fails and the only fix you see is outside `sources/<id>/`, or in a test, another source's fixture, CI or config;
- the contract (SDK, manifest fields) cannot express the source.

Never edit shared code or weaken a check to get green. Say what you tried and the message.

## Messages you will meet

- `still contains CHANGE-ME or the dataset id change_me`: manifest or `DATASETS` key not finished.
- `has no fixture. Run: ingest record ...`: record one.
- `over the 65536 byte limit`: record a narrower request; split the day by local time range inside `fetch`.
- `parse gave different results ... on two calls`: parse is not pure; remove clock, randomness, set or dict ordering.
- `clock-change day (23 or 25 hours ...)`: record the clock-change fixture.
- `fetch makes several requests per day (fixture 'normal-2'), but no fixture was recorded for a clock-change day`: record one, `--name clock-change`.
- `on clock-change day <day>, fixtures ... together give ... periods twice` or `... N of M`: the requests overlap or leave a gap on a 23- or 25-hour day; put slot edges in local time, read the repeated hour by its offset (or `period_start_utc`), or re-record a day that was recorded too early.
- `has no 'not-published' fixture`: record a future day, `--name not-published`; if no future day gets a successful empty answer, stop and ask.
- `was recorded for <day>, before the day it was fetched`: delete that fixture and its golden and record a future day.
- `parse raised ParseError on fixture 'not-published'`: recognise the "nothing yet" shape and return nothing.
- `parse returned N observations for 'not-published'`: a period not published yet is emitted as nothing, not as `None`; skip placeholder rows for unpublished periods (with a comment), or, if the day really has data, record a later one.
- `parse returned observations on <date>, but this fixture was recorded for <day>`: wrong-day fixture, or wrong time-zone or clock-change handling; use `period_start_utc`.
- `parse output for fixture '<name>' differs from ...`: the golden file is stale or parse is wrong; fix parse, or if the change is intended run `ingest golden <id> <dataset> --name <name>` and re-check by eye.
- A `lint-sources` violation with a line number: an import or call outside the allowlist, a symlink, or `period_start_utc` without `period_indexed: true`.
- `suppression comment ... is not allowed in a source`: remove the `noqa` / `type: ignore`; fix what the check reported.
- ruff `TID251` or `DTZ`: banned network or clock call, or a naive datetime; use the client, the window, `period_start_utc`.
- `parse returned 0 observations for an empty body` (or `raised ...`): check the document shape first and raise `ParseError`.
- `fetch made N request(s) for a window that touches M local days` or `... longer than the ... between runs`: request every local day; fewer requests, a shorter window or a slower schedule.
- `YAML reads NO, ON, YES and OFF as true/false`: quote the value in `source.yaml`.

Commands quoted in tool messages omit `uv run`; add it.
