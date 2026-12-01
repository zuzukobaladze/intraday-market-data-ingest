---
name: add-source
description: Use when adding a new public data source (a market operator, exchange or transparency platform) to sources/. Covers research, scaffold, manifest, fixtures, parse, golden check and the pull request.
---

# Add a source

Edit only `sources/<id>/`. Read `AGENTS.md` first; `sources/example/` is the reference.

## 1. Research (before any code)

- Find the provider's terms of use and note the URL and licence. If they forbid automated access, or you cannot find them, stop and ask the human.
- Find out the time convention: UTC timestamps, local time with offset, or local date plus a period number. Period numbers mean `period_indexed: true` and `period_start_utc`; the zone sets `timezone`.
- Find out when data is published (daily at a fixed hour, or continuously) and whether it covers the future. These set `schedule`, `lookback`, `lookahead` and `freshness`; write down why for the pull request.
- Note the unit and currency of each series exactly as the source states them.

## 2. Build

1. `uv run ingest new-source <id>`. It prints the next steps.
2. Fill `source.yaml`; replace every `CHANGE-ME` and rename the dataset (in `scraper.py` `DATASETS` too).
3. Write `fetch` using only the supplied `client`. One response under 64 KB: request one day or one area at a time.
4. Record: `uv run ingest record <id> <dataset> --date YYYY-MM-DD --name normal`. If period-indexed, also a clock-change day (last Sunday of March or October), `--name clock-change`. If the source answers "not published yet" for a future day, record that too, with its own name.
5. Write `parse`: pure, bytes in, observations out, values as `float`, delivery times aware. Raise `ParseError` on an error document, so a failed run is never mistaken for an empty one.
6. `uv run ingest golden <id> <dataset>`.

## 3. Check by eye (no test can do this)

Open the provider's website for the recorded day. Compare two or three values and the period counts with the golden summary (`96 of 96 periods` on a normal day, 92 or 100 on a clock-change day). A parser can be deterministic and wrong.

## 4. Finish

`make check` must pass. Then open a pull request using `.github/pull_request_template.md`: terms link, schedule reasoning, which values you compared and for which day.

## Stop and ask the human when

- the terms forbid or do not mention automated access;
- the data needs a login, key or payment;
- a check fails and the only fix you see is outside `sources/<id>/`, or in a test, another source's fixture, CI or config;
- the contract (SDK, manifest fields) cannot express the source.

Never edit shared code or weaken a check to get green. Say what you tried and the message.

## Messages you will meet

- `still contains CHANGE-ME or the dataset id change_me`: manifest or `DATASETS` key not finished.
- `has no fixture. Run: ingest record ...`: record one.
- `over the 65536 byte limit`: record a narrower request.
- `parse gave different results ... on two calls`: parse is not pure; remove clock, randomness, set or dict ordering.
- `clock-change day (23 or 25 hours ...)`: record the clock-change fixture.
- A `lint-sources` violation with a line number: an import or call outside the allowlist.
- ruff `TID251` or `DTZ`: banned network or clock call, or a naive datetime; use the client, the window, `period_start_utc`.
