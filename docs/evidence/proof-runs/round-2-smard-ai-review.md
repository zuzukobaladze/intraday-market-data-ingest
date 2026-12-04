ADVISORY REVIEW (not a gate)
change origin/main...HEAD (32 files); rubric docs/review-rubric.md at 911b2c3
command: claude -p --safe-mode --tools "" --strict-mcp-config --no-session-persistence --output-format json
model: claude-opus-5-5

# Review: `smard` / `dayahead_generation_forecast`

One dataset, three series (filters 3791, 123, 125), all in DE-LU, PT15M, MWh.

## 1. Terms: **Yes** (the claims need checking against the URL)

- `sources/smard/source.yaml:10` – `url: https://www.smard.de/en/datennutzung`
- `sources/smard/source.yaml:11` – `licence: CC BY 4.0, attribution "Bundesnetzagentur | SMARD.de"`
- `sources/smard/source.yaml:12` – `redistribution: true`
- `sources/smard/source.yaml:6-8` – `No sentence there or in the imprint mentions bots, scraping, APIs or reverse engineering`
- `sources/smard/scraper.py:4-5` – `Bundesnetzagentur does not document it; the community OpenAPI description at https://smard.api.bund.dev does`

CC BY 4.0 allows redistribution with attribution, so `redistribution: true` matches the named licence. The endpoint is marked as undocumented. The manifest says the terms do not forbid reverse engineering, but I cannot open the page to confirm this. The manifest also says CC BY covers "Market data visuals", and it notes that the earlier HEDWIG licence review does not cover forecasts. That makes the URL check important.

## 2. Units: **Cannot tell** (pass-through: Yes)

- `sources/smard/source.yaml:40` – `Energy per quarter-hour (SMARD's download headers say "[MWh]")`
- `sources/smard/source.yaml:45-47` – `unit: MWh` for all three series
- `sources/smard/scraper.py:98` – `values[ms] = None if value is None else float(value)`
- `sources/smard/scraper.py:122` – `value=values[ms]`

`parse` passes values through with only `float()`: no scaling and no sign flip. The JSON names no unit (`{"meta_data":{...},"series":[[ts,value],...]}`), so MWh rests on the comment alone.

The values fit MWh per quarter-hour better than MW:

- Solar peaks at 1760 and 2975 on 30 Nov / 1 Dec (`normal-3.raw`), which is 7–12 GW as power. Read as MW, it would be 1.5–2.6 % of a ~115 GW fleet at noon.
- Solar peaks at 8166 on 19 Oct (`clock-change-3.raw`), which is 33 GW.

## 3. Bounds: **Yes**

- `sources/smard/source.yaml:41-44` – `No published limit: physical guards from installed capacity, well above today's German plus Luxembourg fleet … onshore ~65 GW -> 120 GW x 0.25 h; offshore ~10 GW, 30 GW targeted for 2030 -> 40 GW x 0.25 h; PV ~115 GW -> 240 GW x 0.25 h). Generation cannot be negative.`
- `sources/smard/source.yaml:45-47` – `max: 10000`, `max: 30000`, `max: 60000`, `min: 0`

Each bound is a physical capacity limit with growth headroom, and the arithmetic holds: 40 × 0.25 = 10 000, 120 × 0.25 = 30 000, 240 × 0.25 = 60 000. None come from the fixtures. The highest fixture values are about 1 900 (offshore), 6 200 (onshore) and 8 166 (solar), all far below the bounds. `min: 0` is right for a generation forecast.

The guards depend on the unit being energy per quarter-hour. If SMARD's values were MW, the offshore max of 10 000 would be at about installed capacity, and a real value could reach it.

## 4. Freshness: **Yes**

- `sources/smard/source.yaml:20-21` – `publishes the next day's forecast once a day, observed at 18:06 local`
- `sources/smard/source.yaml:25` – `schedule: "30 19,22 * * *"`
- `sources/smard/source.yaml:35-37` – `normal gap 24 h, 27 h if the first evening run fails; plus a few hours margin` → `freshness: P1DT6H`

The fixtures back up daily publication, weekends included:

- `normal.raw` `created` 1796317590124 = Thu 2026-12-03 18:06 CET.
- `clock-change.raw` `created` 1792857966794 = Sat 2026-10-24 18:06 CEST.

All three series share one daily publication. A freshness of 30 h covers the 24 h normal gap, plus 3 h for one failed 19:30 run, plus margin.

## 5. Lookback: **No**

- `sources/smard/source.yaml:27-33` – `the onshore and solar files of the clock-change week (2026-10-19) were rewritten on 2026-11-03, 9 days after that week ended. Ten days re-fetch such a late correction of the last days of a week … an older one needs a backfill.` → `lookback: P10D`
- `clock-change-2.raw` / `clock-change-3.raw` `created` 1793700204714 / 1793700187513 = 2026-11-03 ~11:03 CET. This confirms the rewrite.
- `sources/smard/scraper.py:76-79` – `created` is unused, and `version` is a format version, not a revision.

The author's own sample shows a revision that reached days delivered 15 days earlier (19 Oct → 3 Nov). P10D from 3 Nov reaches back only to 24 Oct, so if the rewrite changed 19–23 Oct, those changes are missed. P10D does cover one missed run. It is unknown which days the rewrite changed.

A ~P16D lookback would cover the observed case. That window is 18 days, touching at most 4 weeks, so 12 requests, still within 20/min. Whether this is worth it for what may be a one-off clock-change correction is the maintainer's call. The gap is documented.

## 6. Lookahead: **Yes**

- `sources/smard/source.yaml:34` – `lookahead: P1D  # day-ahead forecast: published for the next local day only`
- `normal.meta.json:1` – `"fetched_at": "2026-12-04T10:14:51…"`, file `created` Thu 3 Dec 18:06, so it holds data through 4 Dec.
- `not-published.meta.json:1` – `"recorded_for": "2026-12-05"`, fetched 4 Dec before 18:06, so 5 Dec is not yet published (expected output is empty).

The runs happen after the 18:06 publication, so tomorrow's file is ready. One day ahead matches a day-ahead forecast.

## 7. Names: **Yes**

- `sources/smard/source.yaml:45-47` – `area: DE-LU`, `wind_offshore_dayahead_generation_forecast`, `wind_onshore_dayahead_generation_forecast`, `solar_dayahead_generation_forecast`
- `sources/smard/scraper.py:20-21` – `REGION = "DE-LU"  # SMARD's region…`, `AREA = "DE-LU"`
- `sources/smard/scraper.py:25-29` – the filter id → variable map

`area` is the bidding-zone code. The variables:

- are snake_case;
- contain no area or unit;
- are readable without SMARD documentation;
- are not copied provider labels ("Prognostizierte Erzeugung", "Photovoltaik").

The one point to check is `dayahead`. Strict snake_case of "day-ahead" would be `day_ahead`, so check this against how other sources in the repo spell it.

## 8. Not published vs error: **Yes**

- Fixtures `not-published.raw`, `not-published-2.raw` and `not-published-3.raw` exist, recorded with `"status": 200` and `recorded_for` 2026-12-05.
- Their sha256 is identical to the matching `normal*` fixtures. This is legitimate: it is the same weekly file, requested for a day that is still null in it.
- `sources/smard/scraper.py:73-81` – an exact key set, `version != 1` and `series is not a list` each raise `ParseError`.
- `sources/smard/scraper.py:86-97` – malformed entries, timestamps outside the week, off-grid or duplicate timestamps each raise `ParseError`.
- `sources/smard/scraper.py:99-109` – `a requested period missing from the file is a truncated or changed file` raises `ParseError`.
- `sources/smard/scraper.py:110-117` – `Nulls after the last value are periods SMARD has not published yet` → emitted as nothing.
- No `http.not_published_status` is declared.

"Not published" is recognised by its shape: every quarter-hour is present, with trailing nulls. An empty `series` raises an error because the requested periods are missing.

Two limits remain:

- A feed that stops mid-week looks like "not published"; only `freshness` would catch it.
- On a Sunday, the 19:30 run asks for next week's file (`source.yaml:22-24`). If SMARD publishes late, that request gets a 404 and the run fails instead of yielding nothing. The 22:30 run would recover.

## 9. Rate limit: **Yes**

- `sources/smard/scraper.py:45-59` – one request per (week, filter).
- `sources/smard/source.yaml:15-17` – `rate_limit_per_minute: 20`

The window runs from today − 10 to today + 1, at most 12 local days. Twelve consecutive days touch at most 3 Monday-based weeks; touching 4 weeks needs at least 16 days.

Requests per run: 3 weeks × 3 filters = **9**. There is only one dataset, and the runs at 19:30 and 22:30 never fall in the same minute, so the peak is **9 ≤ 20**.

## 10. Checked by eye: **Cannot tell**

No file in the change records a comparison with smard.de. The pull request description is not part of this input.

## 11. Every field accounted for: **Yes**

- Fields in each record: `meta_data.version`, `meta_data.created`, and `series[i] = [epoch_ms, value]`.
- `sources/smard/scraper.py:76-79` – `meta_data.created … is unused … version is checked`
- `sources/smard/scraper.py:93-98, 118-123` – `ms` becomes `delivery_start`, `value` becomes `value`.
- `sources/smard/scraper.py:23-24` – `Filters left out: 715 (other), 122 (total) and 5097 (wind plus PV…)`

Every field is either used or dropped with a comment. The omitted filters are documented as well.

## For the human reviewer to check by eye

1. Open https://www.smard.de/en/datennutzung and the imprint. Confirm that CC BY 4.0 covers the forecast ("Prognostizierte Erzeugung") data and that nothing forbids automated retrieval.
2. On smard.de "Market data visuals", forecasted generation, DE-LU, quarter-hour: confirm the unit is MWh rather than MW. Compare offshore for 2026-12-02 00:00 with `normal.raw`.
3. Read the PR description for the 2–3 values and period counts compared, with day and page. That should include the 100 quarter-hours on 2026-10-25.
4. Find out which days the 2026-11-03 rewrite of the onshore and solar week of 19 Oct changed. If it reached 19–23 Oct, consider `lookback: P16D` (12 requests).
5. Check what a 404 on next week's file does to a Sunday run: does it fail all 9 requests? Check how often publication slips past 19:30.
6. Compare the capacity figures in `source.yaml:42-44` (onshore ~65 GW, offshore ~10 GW, PV ~115 GW) with SMARD's installed-capacity page or the Marktstammdatenregister.
7. Compare the spelling `dayahead` vs `day_ahead` with the variable names of the existing sources in the repo.
