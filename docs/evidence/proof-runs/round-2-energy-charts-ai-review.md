ADVISORY REVIEW (not a gate)
change origin/main...HEAD (32 files); rubric docs/review-rubric.md at 911b2c3
command: claude -p --safe-mode --tools "" --strict-mcp-config --no-session-persistence --output-format json
model: claude-opus-5-5

### 1. Terms: **Yes**, based on what the manifest claims

- `source.yaml:12` `licence: CC BY 4.0 (Bundesnetzagentur | SMARD.de, via Energy-Charts.info; attribution to Energy-Charts.info required) for AT, DE-LU, PL`
- `source.yaml:13` `redistribution: true`
- `source.yaml:6-7` quotes the site: "The data on the Energy-Charts can also be downloaded automatically via our API."
- `source.yaml:9-10` says SK is excluded because its data is "for private and internal use only".
- `scraper.py:2` names the "documented `/price` endpoint".
- Every fixture carries `"license_info":"CC BY 4.0 (creativecommons.org/licenses/by/4.0) from Bundesnetzagentur | SMARD.de"`, and `scraper.py:49-51` fails the run if a response stops starting with `CC BY 4.0`.

CC BY 4.0 allows redistribution with attribution, so `redistribution: true` is consistent with the stated licence. The endpoint is documented, so reverse engineering does not arise. Two caveats:

- `terms.url` (`https://api.energy-charts.info/`) is the API documentation, not a terms page.
- `redistribution: true` comes with an attribution duty (Energy-Charts.info and BNetzA/SMARD). The manifest records that duty, but nothing in this change shows whether downstream consumers receive it.

### 2. Units: **Yes**

- Every fixture has `"unit":"EUR / MWh"`.
- `source.yaml:40-42` declares `unit: EUR/MWh`, which is the same unit with different spacing, as `source.yaml:37` notes.
- `scraper.py:52-53` raises `ParseError` unless `doc.get("unit") != UNIT` is false, with `UNIT = "EUR / MWh"`.
- `scraper.py:79` `value=None if price is None else float(price)`. There is no scaling, currency conversion or sign change.

PL is reported in EUR, which matches SDAC coupling in EUR. One comparison against a PLN source would still be worth doing (see the human list).

### 3. Bounds: **Yes**

- `source.yaml:38-39` "Bounds track the SDAC harmonised clearing price limits (-500..4000) … raise them if the limits move."
- `source.yaml:40-42` `min: -500, max: 4000` for DE-LU, AT and PL.

All three zones are SDAC zones, so the harmonised maximum and minimum clearing prices apply to each of them. The bounds are not derived from the fixtures: the recorded values run from `-0.01` (`clock-change.raw`) to `421.83` (`normal-3.raw`, PL), far inside the limits.

The risk is that the HMMCP methodology raises the maximum automatically, by +1,000 after a trigger and a transition period. Once that happens, a valid price above 4,000 fails the run until someone edits the manifest. The comment acknowledges this, but nothing enforces it.

### 4. Freshness: **Yes**

- `source.yaml:32-34` "One auction a day: about 24 h between new values, plus the unknown SMARD and Energy-Charts delay and the 1 h schedule, plus a margin." `freshness: P1DT6H`
- `source.yaml:26` `schedule: "15 * * * *"`

All three series get one new day of values per day, so the normal gap is about 24 h (25 h around the October clock change). The 1 h schedule adds up to an hour. That leaves about 4–5 h of margin for a late SDAC publication plus the SMARD-to-Energy-Charts lag. That is reasonable, but nothing in the change measures the lag, so it is unverified (see the human list).

### 5. Lookback: **Yes**

- `source.yaml:28-30` "Auction results are final once published; revisions are not documented (unknown). One day back covers many missed hourly runs." `lookback: P1D`
- The fixture fields are only `license_info`, `unix_seconds`, `price`, `unit` and `deprecated`. There is no version, revision or status field.

Day-ahead auction results are final once published. With an hourly schedule, P1D covers many missed runs. One edge case: `scraper.py:77-79` stores a null price as `None`. If Energy-Charts later fills such a gap, it is picked up only within the one-day lookback.

### 6. Lookahead: **Yes**

- `source.yaml:31` `lookahead: P1D  # tomorrow's auction is the furthest ahead published`
- The meta files show the recorded days were fetched on 2026-12-04:
  - the normal days (2026-11-30) and clock-change days (2026-10-25) lie in the past;
  - the not-published fixtures are for 2026-12-10, six days ahead, and return 404.

The day-ahead auction delivers tomorrow, so P1D is correct. No fixture shows the "tomorrow, before about 12:45" case (see question 8).

### 7. Names: **Yes**

- `source.yaml:40-42` uses `area: DE-LU`, `AT`, `PL` and `variable: dayahead_price`.
- `scraper.py:13` maps the provider's `bzn` codes to these areas. The comment says they coincide.
- `scraper.py:74` `variable="dayahead_price"`

The areas are bidding-zone codes. The variable is snake_case, readable on its own, and contains no area or unit. There is a single product (the SDAC 15-minute auction), so no runs need separating. No provider abbreviation is copied into a variable.

### 8. Not published vs error: **No** (one hole)

What works:

- Each zone has a not-published fixture: `not-published.raw`, `-2.raw` and `-3.raw` all contain `no content available`, and the meta files record `"status": 404` for 2026-12-10.
- `source.yaml:20` `not_published_status: [404]` is justified by those recordings.
- `scraper.py:34-37` returns nothing only when `raw.content == NOT_PUBLISHED_BODY`, and any other 404 body raises `ParseError`.
- Non-JSON, a missing `price`, a changed licence or unit, non-list arrays, length mismatches and off-grid or non-contiguous timestamps all raise (`scraper.py:41-68`).

The holes:

- **Empty arrays pass silently.** A 200 response with `"unix_seconds":[],"price":[]` passes every check at `scraper.py:57-60`, and the loop yields nothing. That is "returning nothing" for a shape that was never recorded. It should raise `ParseError`, unless the API is shown to send it for "not yet", in which case it should be recorded as a fixture.
- **Partial or wrong days are not detected.** Nothing checks that the timestamps cover the requested local day (92, 96 or 100 periods starting at local midnight of `raw.meta["day"]`). A truncated day, or a different day, would be stored without an error.
- **Null prices are ambiguous.** `scraper.py:77-79` stores them as `None`. If the API pads unpublished periods with null, "not published" becomes indistinguishable from "published without a value".

### 9. Rate limit: **No**, if read literally; it works only through client pacing

- `source.yaml:18` `rate_limit_per_minute: 2`
- `scraper.py:23-24` sends one request per local day per zone.
- `source.yaml:25` "3 areas x 3 local days = 9 requests, 4.5 minutes at 2 per minute."

The sum: the window is lookback P1D plus lookahead P1D, so 3 local days (yesterday, today, tomorrow). That gives 3 days × 3 zones = **9 requests per run**. This is the only dataset, so nothing else coincides: **9 requests in the minute against a limit of 2.**

The run stays within the limit only if the SDK paces requests to 2 per minute and honours `Retry-After`, as `source.yaml:17` states. It then takes about 4–5 minutes, which fits easily in the hour. If `local_days` ever returns a fourth partial day, it becomes 12 requests, about 6 minutes.

Most of those requests re-fetch final data: 216 requests a day for data that changes once a day. The load could be cut by restricting the schedule to the publication window plus one catch-up run, for example `15 12-18 * * *` and `15 6 * * *`.

### 10. Checked by eye: **Cannot tell**

No file in the change records a comparison with the provider's website. The pull request description is not part of this input.

### 11. Every field accounted for: **Yes**

The fields of one record (identical in all `normal*` fixtures) are `license_info`, `unix_seconds`, `price`, `unit` and `deprecated`. Each is handled:

| Field | Where it is handled |
|---|---|
| `unix_seconds` | becomes `delivery_start` (`scraper.py:76`) |
| `price` | becomes `value` (`scraper.py:79`) |
| `unit` | checked (`scraper.py:52`) and declared (`source.yaml:40-42`) |
| `license_info` | checked, not stored (`scraper.py:47-51`) |
| `deprecated` | dropped on purpose: "unused, a six-month notice that the endpoint will go" (`scraper.py:48`) |

Dropping `deprecated` silently means its six-month warning reaches no one. Logging it, or failing the run when it is `true`, would turn the notice into an alert.

### Other notes

- No fixture covers the spring-forward day (23 h, 92 periods).
- Before the 15-minute switch on 2025-10-01, the data is hourly. A backfill into that period would fail at `scraper.py:67` (step ≠ 900). This fails loudly rather than corrupting data.

## For the human reviewer to check by eye

1. Open `https://api.energy-charts.info/` (the `/price` operation in openapi.json). Confirm:
   - CC BY 4.0 applies for `DE-LU`, `AT` and `PL`, and SK is private-use only;
   - the required attribution wording;
   - the 2 requests per minute limit for `/price`.
2. Open the pull request description. Check which values and period counts were compared, and on which Energy-Charts page. Good candidates:
   - DE-LU 2026-11-30 00:00 CET = `200.29`, 96 periods;
   - DE-LU 2026-10-25, 100 periods.
3. On energy-charts.info or ENTSO-E, compare PL 2026-11-30 20:00–20:15 CET against `421.83`, to confirm the PL series is in EUR and not PLN.
4. Check the AT clock-change day. On 2026-10-25, AT sits at about 200–290 EUR/MWh all day while DE-LU sits near 0. Confirm on the Energy-Charts price chart that this spread is real and that the fixture is not mislabelled.
5. On the SDAC or ACER HMMCP page, confirm that the current limits are −500 / +4000 EUR/MWh and that no increase is pending.
6. Request tomorrow's prices before about 12:45 CET. Confirm the answer is the same 404 `no content available` and not a 200 with empty arrays or null prices.
7. Note at what time Energy-Charts first shows tomorrow's prices on a normal day. This tests the P1DT6H freshness margin and the hourly schedule.
