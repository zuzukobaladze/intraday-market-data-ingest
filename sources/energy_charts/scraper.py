"""Energy-Charts (Fraunhofer ISE) public API: day-ahead prices, one request per
bidding zone per local day, from the documented `/price` endpoint."""

import json
from collections.abc import Iterable
from datetime import UTC, datetime

from ingest.sdk import Observation, ParseError, RawPayload, SourceClient, Window

TZ = "Europe/Berlin"  # must equal `timezone` in source.yaml
# Energy-Charts `bzn` code -> market area code. They coincide for these zones. Only
# zones whose /price data is CC BY 4.0: SK, also next to CZ, is private use only.
AREAS = {"DE-LU": "DE-LU", "AT": "AT", "PL": "PL"}
LICENCE_PREFIX = "CC BY 4.0"
UNIT = "EUR / MWh"  # as the response spells it; declared as EUR/MWh in source.yaml
STEP = 900  # seconds: 15-minute products since the SDAC switch on 2025-10-01
# The fixed body of the 404 a day without data yet gets (recorded as not-published).
NOT_PUBLISHED_BODY = b"no content available"


class DayaheadPrices:
    def fetch(self, window: Window, client: SourceClient) -> Iterable[RawPayload]:
        for day in window.local_days(TZ):
            for bzn in AREAS:
                # A bare date is read as the whole local day of the zone (CET/CEST
                # for all three), so 23- and 25-hour days come out complete.
                yield client.get(
                    "/price",
                    params={"bzn": bzn, "start": str(day), "end": str(day)},
                    meta={"day": str(day), "bzn": bzn},
                )

    def parse(self, raw: RawPayload) -> Iterable[Observation]:
        if raw.status == 404:
            if raw.content == NOT_PUBLISHED_BODY:
                return  # nothing published for that day yet
            raise ParseError(f"HTTP 404 with an unexpected body: {raw.content[:200]!r}")
        bzn = raw.meta.get("bzn", "")
        if bzn not in AREAS:
            raise ParseError(f"payload meta names no known bidding zone: {bzn!r}")
        try:
            doc = json.loads(raw.content)
        except ValueError as e:
            raise ParseError(f"not JSON: {raw.content[:200]!r}") from e
        if not isinstance(doc, dict) or "price" not in doc:
            raise ParseError(f"not an Energy-Charts price document: {str(doc)[:200]}")
        # license_info: checked, so data whose licence stops being CC BY 4.0 is never
        # stored. deprecated: unused, a six-month notice that the endpoint will go.
        licence = doc.get("license_info")
        if not isinstance(licence, str) or not licence.startswith(LICENCE_PREFIX):
            raise ParseError(f"{bzn}: licence is no longer CC BY 4.0: {licence!r}")
        if doc.get("unit") != UNIT:
            raise ParseError(f"{bzn}: unexpected unit {doc.get('unit')!r}")
        times, prices = doc.get("unix_seconds"), doc["price"]
        # The schema allows null arrays, but "nothing yet" is the 404 above: a null,
        # missing or empty array is not a recorded answer, so it fails the run.
        if not isinstance(times, list) or not isinstance(prices, list):
            raise ParseError(f"{bzn}: unix_seconds or price is not a list")
        if not times or not prices:
            raise ParseError(f"{bzn}: a successful answer with no prices")
        if len(times) != len(prices):
            raise ParseError(f"{bzn}: {len(times)} timestamps but {len(prices)} prices")
        previous = None
        for ts, price in zip(times, prices, strict=True):
            if not isinstance(ts, int) or ts % STEP:
                raise ParseError(
                    f"{bzn}: timestamp {ts!r} is not on the 15-minute grid"
                )
            if previous is not None and ts - previous != STEP:
                raise ParseError(f"{bzn}: step {previous} -> {ts} is not 15 minutes")
            previous = ts
            if price is not None and not isinstance(price, int | float):
                raise ParseError(f"{bzn}: price {price!r} at {ts} is not a number")
            yield Observation(
                area=AREAS[bzn],
                variable="dayahead_price",
                # Timestamps mark the start of the period (API documentation).
                delivery_start=datetime.fromtimestamp(ts, UTC),
                # null: the API lists the period but gives no price for it; stored
                # as None, never as a value.
                value=None if price is None else float(price),
            )


DATASETS = {"dayahead_prices": DayaheadPrices()}
