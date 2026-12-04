"""SMARD.de (Bundesnetzagentur) forecast generation, wind and solar, DE-LU bidding zone.

Endpoint: `/app/chart_data/{filter}/{region}/{filter}_{region}_quarterhour_{ts}.json`,
the JSON the "Market data visuals" chart pages of smard.de load. Bundesnetzagentur does
not document it; the community OpenAPI description at https://smard.api.bund.dev does.
One file holds one week, Monday 00:00 to Monday 00:00 Europe/Berlin, `ts` being the
week's start in UTC epoch milliseconds (about 15 KB per file). Periods of the week not
published yet are present with the value null.
"""

import json
from collections.abc import Iterable
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from ingest.sdk import Observation, ParseError, RawPayload, SourceClient, Window

TZ = "Europe/Berlin"  # must equal `timezone` in source.yaml
ZONE = ZoneInfo(TZ)
REGION = "DE-LU"  # SMARD's region for the bidding zone (its "DE" excludes Luxembourg)
AREA = "DE-LU"
QUARTER_HOUR_MS = 15 * 60 * 1000
# SMARD filter id ("Prognostizierte Erzeugung" module) -> variable. Filters left out:
# 715 (other), 122 (total) and 5097 (wind plus PV, the sum of the three below).
FILTERS = {
    "3791": "wind_offshore_dayahead_generation_forecast",
    "123": "wind_onshore_dayahead_generation_forecast",
    "125": "solar_dayahead_generation_forecast",
}


def _monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _local_midnight_ms(day: date) -> int:
    return int(datetime.combine(day, time(0), tzinfo=ZONE).timestamp() * 1000)


class DayaheadGenerationForecast:
    def fetch(self, window: Window, client: SourceClient) -> Iterable[RawPayload]:
        # One request per filter and week: the window's days that fall in one week are
        # all in the same file, so parse keeps exactly the days named in `meta`. A
        # P10D lookback touches at most three weeks: at most nine requests.
        weeks: dict[date, list[date]] = {}
        for day in window.local_days(TZ):
            weeks.setdefault(_monday(day), []).append(day)
        for monday, days in weeks.items():
            ts = _local_midnight_ms(monday)
            for fid in FILTERS:
                yield client.get(
                    f"/app/chart_data/{fid}/{REGION}/{fid}_{REGION}_quarterhour_{ts}.json",
                    meta={
                        "filter": fid,
                        "week": str(monday),
                        "first_day": str(days[0]),
                        "last_day": str(days[-1]),
                    },
                )

    def parse(self, raw: RawPayload) -> Iterable[Observation]:
        try:
            variable = FILTERS[raw.meta["filter"]]
            monday = date.fromisoformat(raw.meta["week"])
            first = date.fromisoformat(raw.meta["first_day"])
            last = date.fromisoformat(raw.meta["last_day"])
        except (KeyError, ValueError) as e:
            raise ParseError(f"payload meta lacks the request: {raw.meta!r}") from e
        try:
            doc = json.loads(raw.content)
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            raise ParseError(f"not JSON: {e}") from e
        if not isinstance(doc, dict) or set(doc) != {"meta_data", "series"}:
            raise ParseError(f"not a SMARD chart_data file: {str(doc)[:200]!r}")
        meta, series = doc["meta_data"], doc["series"]
        # meta_data.created (when SMARD wrote the file, epoch ms) is unused: the client
        # stamps when we learned the values. version is checked: a new format must fail.
        if not isinstance(meta, dict) or meta.get("version") != 1:
            raise ParseError(f"unexpected meta_data: {meta!r}")
        if not isinstance(series, list):
            raise ParseError("series is not a list")
        start_ms = _local_midnight_ms(monday)
        end_ms = _local_midnight_ms(monday + timedelta(days=7))
        values: dict[int, float | None] = {}
        for entry in series:
            if (
                not isinstance(entry, list)
                or len(entry) != 2
                or type(entry[0]) is not int
                or not (entry[1] is None or type(entry[1]) in (int, float))
            ):
                raise ParseError(f"malformed series entry {entry!r}")
            ms, value = entry
            if not start_ms <= ms < end_ms or ms % QUARTER_HOUR_MS or ms in values:
                raise ParseError(
                    f"timestamp {ms} is not a new quarter-hour of week {monday}"
                )
            values[ms] = None if value is None else float(value)
        # SMARD lists every quarter-hour of the week, null where it has no value: a
        # requested period missing from the file is a truncated or changed file.
        wanted = range(
            _local_midnight_ms(first),
            _local_midnight_ms(last + timedelta(days=1)),
            QUARTER_HOUR_MS,
        )
        if missing := [ms for ms in wanted if ms not in values]:
            raise ParseError(
                f"{len(missing)} requested quarter-hours missing, first {missing[0]}"
            )
        # Nulls after the last value are periods SMARD has not published yet (the rest
        # of the current week; tomorrow before ~18:00): emitted as nothing. A null
        # before it is a published period without a value: emitted as None.
        published = [ms for ms, v in values.items() if v is not None]
        last_published = max(published, default=start_ms - 1)
        for ms in wanted:
            if ms > last_published:
                break
            yield Observation(
                area=AREA,
                variable=variable,
                delivery_start=datetime.fromtimestamp(ms / 1000, tz=UTC),
                value=values[ms],
            )


DATASETS = {"dayahead_generation_forecast": DayaheadGenerationForecast()}
