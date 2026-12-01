"""Reference source. A real scraper has the same two methods per dataset: `fetch` gets
bytes, `parse` turns bytes into observations. Keep them separate (see the why below)."""

from collections.abc import Iterable
from datetime import date

from ingest.sdk import (
    Observation,
    RawPayload,
    SourceClient,
    Window,
    period_start_utc,
    periods_in_day,
)

TZ = "Europe/Prague"  # must equal `timezone` in source.yaml


class Prices:
    def fetch(self, window: Window, client: SourceClient) -> Iterable[RawPayload]:
        # The only method allowed to use `client`. This example is offline, so it
        # builds the "response" itself: one CSV payload per local day in the window.
        for day in window.local_days(TZ):
            # A day has 92, 96 or 100 periods; periods_in_day knows which.
            lines = ["date,period,value"] + [
                f"{day},{i},{50 + i % 24}"
                for i in range(1, periods_in_day(day, TZ) + 1)
            ]
            yield RawPayload(
                content="\n".join(lines).encode(),
                media_type="text/csv",
                url=f"https://example.invalid/prices?date={day}",
                status=200,
                # Sources may not read the clock; the window end is a fine stand-in.
                fetched_at=window.end,
            )

    def parse(self, raw: RawPayload) -> Iterable[Observation]:
        # Pure: bytes in, observations out, so any stored payload can be re-parsed
        # later and tested without a network.
        for line in raw.content.decode().splitlines()[1:]:  # skip the header
            day, period, value = line.split(",")
            yield Observation(
                area="CZ",
                variable="price",
                # Never add minutes to local midnight yourself: this helper owns the
                # clock-change arithmetic.
                delivery_start=period_start_utc(
                    date.fromisoformat(day), int(period), TZ
                ),
                value=float(value),  # builtin float, never a string or Decimal
            )


DATASETS = {"prices": Prices()}
