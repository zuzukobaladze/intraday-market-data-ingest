# Advisory review of the OTE source commit, 2026-12-03

Provenance (read before the result):

- Change reviewed: the commit that added `sources/ote/`, `5547ece^..5547ece` (a single commit, so the two-dot and merge-base forms are the same range).
- Command: `make ai-review BASE=5547ece^ HEAD=5547ece`. At the time the target ran `claude -p --safe-mode --tools "" --strict-mcp-config --no-session-persistence` with plain text output.
- Rubric: `docs/review-rubric.md` as committed in 583e22b.
- **This is the second run on this commit, not an out-of-sample result.** Question 3 (bounds) was rewritten after the first run on the same commit. That run judged the imbalance price guards (±1e6 CZK/MWh) "wide" against the fixture values and missed the bounds problem that failed on the first live outlier. The first run's output is not kept.
- Model: not recorded. The target did not print the model then (it does now). It was the CLI default; the canary sessions run minutes earlier reported claude-opus-5-5 as that default.
- The quoted provider values are a few from the fixtures already committed in `sources/ote/fixtures/`.

Output, verbatim:

ADVISORY REVIEW (not a gate)
5547ece^..5547ece, 59 changed files, rubric docs/review-rubric.md

## 1. Terms

**Cannot tell.** `sources/ote/source.yaml:5` "url: https://www.ote-cr.cz/en/documentation/term-of-use", `:6` "licence: OTE terms of use; reproduction of content needs OTE consent", `:7` "redistribution: false".

The manifest says nothing about whether automated access is allowed. `redistribution: false` is consistent with the stated licence, since reproduction needs consent. The URL path ("term-of-use", singular) may also be a typo.

## 2. Units

**Cannot tell.** `sources/ote/scraper.py:92` "value=float(text)" passes values through with no scaling, currency rate or sign change. No fixture names a unit or currency (no attribute, no field name). Per dataset:

- **ida_prices**: `scraper.py:109` "\"InEur\": \"true\"" asks for EUR, which supports EUR/MWh for `ida*_price`. `ida*_volume` is declared MWh (`source.yaml:21`), but every value in the fixtures has exactly one decimal (`fixtures/ida_prices/normal.raw:1` "<Volume>13.7</Volume>", "10.4", "10.5"; `normal-3.raw:1` "0.6", "1.4"). Quarter-hour energy from 0.1 MW lots would sometimes end in .025 or .075, as the other datasets do. The field may be MW, not MWh.
- **intraday_continuous**: `scraper.py:120` "yield {}, \"all\"" sends no `InEur`, so the currency is the provider's default. The size of the values (`normal.raw:1` "<Price>193.18</Price>" against a DAM price of 212.74 the same day) suggests EUR, not CZK. Volumes are multiples of 0.025 ("117.500", "128.775"), which fits MWh.
- **dayahead_prices**: no `InEur` (`scraper.py:128`). The values ("212.74") fit EUR/MWh. `VolumeTotal` is in multiples of 0.025 ("1033.400", "738.125"), which fits MWh.
- **imbalance_settlement**: the declared CZK units (`source.yaml:58-65`) agree with the fixture arithmetic. `clock-change.raw:1` "ReCost 41527.370" / "PriceWARE 6516.97" ≈ 6.4 MWh of balancing energy, and "ImbalanceCost -38738.850" / "SystemImbalance -12.74437" ≈ 3040 ≈ "SettlImbalancePrice 3061.590". That points to CZK, not thousands of CZK.

## 3. Bounds

**No.** `source.yaml` has no comment beside any bound.

- **Market limits, but uncommented**: `ida*_price` and `intraday_continuous.price` ±9999 (`:20,22,24,33`) match the SIDC/IDA harmonised limits. `dayahead_prices.price` and `hourly_price` −500/4000 (`:43-44`) match the SDAC harmonised limits. These hold, but the change should say so, because the limits are revised from time to time.
- **Volume and energy series with no stated reason**:
  - `ida*_volume`, `volume`, `volume_total` 0..100000 MWh (`:21,23,25,34,45`). 100,000 MWh per quarter-hour is 400 GW, far above anything physical in CZ, but nothing says that is the reasoning.
  - `system_imbalance`, `rounded_imbalance` ±5000, `positive_imbalance` 0..5000, `negative_imbalance` −5000..0, `sum` 0..10000 (`:53-57`). These are round numbers about two orders above the fixture values (−12.7, 89.3, 38.3).
- **No market limit, and nothing stated about what the quantity is or why the bound holds**:
  - `re_cost` and `imbalance_cost` ±1,000,000,000 CZK (`:58-59`).
  - `settl_imbalance_price`, `settl_counter_imbalance_price`, `price_ware`, `price_re`, `price_waim`, `price_curve` ±1,000,000 CZK/MWh (`:60-65`).

  These are round numbers 2–4 orders above the fixtures ("PriceWARE 6516.97", "ReCost 94222.280"). `price_ware` and `price_re` are a cost divided by the balancing-energy volume. When that volume is near zero, the result is unbounded, and one such value fails the whole run.

## 4. Freshness

**No.**

- **ida_prices**: `source.yaml:17` "freshness: PT12H". Each auction runs once per delivery day, so `ida1_*`, `ida2_*` and `ida3_*` each get new values about every 24 h. IDA3 covers only 12:00–24:00 (`normal-3.raw:1` starts at "<PeriodIndex>49</PeriodIndex>"). At 12 h, this would alarm every day.
- **dayahead_prices**: `:40` "freshness: P1D". It is published once a day, so the normal gap is 24 h and P1D leaves no margin. A late or fallback auction would alarm.
- **intraday_continuous**: `:30` "freshness: PT1H". Cannot tell whether OTE publishes these results during the delivery day or only after it. No fixture shows a partly published current day.
- **imbalance_settlement**: `:50` "freshness: P2D". This is enough if the daily result is published every calendar day by D+1. It is not enough if publication skips non-working days, because a Friday-to-Monday gap is about 72 h. Cannot tell from the input.

## 5. Lookback

**Cannot tell** for imbalance_settlement. Yes for the others.

- **imbalance_settlement**: every item has a revision field (`imbalance_settlement/normal.raw:1` "<Version>0</Version>"). `fetch` always asks for version 0 (`scraper.py:152` "yield {\"Version\": \"0\"}, \"v0\""). `parse` drops `Version`, because it is not in `numeric` (`scraper.py:133-149`). Nothing says what version 0 is (daily, preliminary or latest), or whether later monthly or final settlements change the values. If they do, `lookback: P4D` (`source.yaml:49`) cannot pick up corrections made weeks later. P4D with an hourly schedule does cover one missed run.
- **ida_prices** and **dayahead_prices** (`:15,38` "P2D"): auction results are final once published, and P2D covers missed runs at 10 or 15 minutes.
- **intraday_continuous** (`:29` "P1D"): covers yesterday's closing values and one missed 5-minute run.

## 6. Lookahead

**Yes.** `source.yaml:16` and `:39` "lookahead: P1D" for ida_prices and dayahead_prices. Both have auctions for D+1 that are published on D−1 (DAM, IDA1, IDA2). No lookahead is set for intraday_continuous or imbalance_settlement (`:26-31`, `:46-51`), which is right for continuous-trade results and settlement.

The fixtures do not demonstrate this. The `normal` and `clock-change` files were recorded for past days (`normal.meta.json:1` "recorded_for": "2026-11-26", "fetched_at": "2026-12-01…"). The `not-published` files were recorded four days ahead and are empty.

## 7. Names

**No.** Variables are produced mechanically from provider field names (`scraper.py:100` "return _snake(name)").

- **Too generic to stand alone**: `price` and `volume` are used by intraday_continuous (`source.yaml:33-34`), and `price` again by dayahead_prices (`:43`), all with `area: CZ`. They are not specific enough, and if series are keyed by area and variable they collide. Use, for example, `dayahead_price` and `intraday_continuous_weighted_avg_price`.
- **Unclear name and resolution**: `hourly_price` (`:44`) is the average of the four quarter-hour prices. In `dayahead_prices/normal.raw:1`, 212.74, 210.50, 213.32 and 218.36 average to "<HourlyPrice>213.73". It is declared `PT15M` but is an hourly value repeated four times, and it can be derived from `price`. `volume_total` does not say what is totalled.
- **Copied field names or abbreviations that need OTE's documentation**:
  - `sum` (`:54`) is the gross imbalance volume. "PositiveImbalance 38.32888" + |"NegativeImbalance -50.98206"| = "Sum 89.31094".
  - `rounded_imbalance` (`:57`)
  - `re_cost` (`:58`)
  - `settl_imbalance_price` and `settl_counter_imbalance_price` (`:60-61`)
  - `price_ware`, `price_re`, `price_waim` and `price_curve` (`:62-65`)
  - `ida1_*`, `ida2_*` and `ida3_*` use the IDA acronym. That is borderline, because the term is market-standard.

## 8. Not published vs error

**No.** `scraper.py:72-79` rejects documents that are not XML or that contain a SOAP fault. After that, `scraper.py:80` "for item in root.iter(f\"{{{NS}}}Item\")" returns nothing whenever there are no `Item` elements in the namespace. That happens for the expected empty `<Result/>` (`dayahead_prices/not-published.raw:1`), but also for any other well-formed document: a different response element, a missing `Result`, or a namespace change. `parse` never checks for the specific `<…Response><Result/></…Response>` shape.

Also, `scraper.py:87` "if name in self.numeric and text" silently skips an empty value. A numeric field that is missing entirely is not noticed either.

## 9. Rate limit

**Yes.** All four schedules coincide at minute 0 (`source.yaml:13` "*/10", `:27` "*/5", `:36` "*/15", `:47` "0 * * * *"). Requests per run, counting local days in the window times requests per day (`scraper.py:59-60`):

| Dataset | Window | Days | Requests/day | Requests |
|---|---|---|---|---|
| ida_prices | P2D back + P1D ahead | 4 | 3 (`AUCTIONS`, `:21`) | 12 |
| intraday_continuous | P1D back | 2 | 1 | 2 |
| dayahead_prices | P2D back + P1D ahead | 4 | 1 | 4 |
| imbalance_settlement | P4D back | 5 | 1 | 5 |

Sum: 12 + 2 + 4 + 5 = **23 ≤ 30** (`:10` "rate_limit_per_minute: 30"). If each window touches one more local day at its edges, the sum is 15 + 3 + 5 + 6 = 29. That is still within the limit, but with almost no headroom.

## 10. Checked by eye

**Cannot tell.** No file in the change records a comparison with OTE's website.

## 11. Every field accounted for

**No.** No dropped field has a comment.

| Dataset (first record) | Fields | Used as series | Used otherwise | Dropped, no comment |
|---|---|---|---|---|
| dayahead_prices | Date, PeriodResolution, PeriodIndex, PeriodInterval, Price, HourlyPrice, VolumeTotal | Price, HourlyPrice, VolumeTotal | Date, PeriodIndex | PeriodResolution, PeriodInterval |
| ida_prices | Date, PeriodResolution, PeriodIndex, PeriodInterval, Auction, Price, Volume | Price, Volume | Date, PeriodIndex, Auction (in name) | PeriodResolution, PeriodInterval |
| intraday_continuous | Date, PeriodResolution, PeriodIndex, Price, Volume | Price, Volume | Date, PeriodIndex | PeriodResolution |
| imbalance_settlement | Version, Date, PeriodResolution, PeriodIndex, + 13 numeric | all 13 numeric | Date, PeriodIndex | Version, PeriodResolution |

Ignoring `PeriodResolution` is also a correctness risk. If the provider ever returned PT60M items, `period_start_utc` (`scraper.py:83`) would place them at the wrong times. `PeriodInterval` ("02a:00-02a:15") could cross-check the index on clock-change days.

## For the human reviewer to check by eye

1. Open https://www.ote-cr.cz/en/documentation/term-of-use. Check that it loads, whether it permits automated retrieval, and whether `redistribution: false` is right.
2. On OTE's IDA results page for 2026-11-26 (IDA1), check whether volume is shown in MW or MWh, and compare period 1 with "Price 215.19" and "Volume 13.7".
3. In OTE's imbalance settlement documentation, find what `Version` 0 means, whether later versions revise values and how long after delivery, and whether daily results are published on weekends and holidays.
4. On OTE's DAM and IDA pages, check the publication times. This decides whether `ida_prices` PT12H and `dayahead_prices` P1D are too short.
5. On OTE's continuous intraday results page, check whether results for today appear during the day or only after it. This decides `intraday_continuous` PT1H.
6. On the SDAC and SIDC sites, confirm the current harmonised limits (DAM −500/4000 EUR/MWh, IDA/continuous ±9999), and add them as comments in `source.yaml`.
7. In the pull request description, check which values and period counts were compared with OTE's site, for which day and on which page.
