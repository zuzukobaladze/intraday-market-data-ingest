"""Reference source. A real scraper has the same two methods per dataset: `fetch` gets
bytes, `parse` turns bytes into observations. Keep them separate (see the why below)."""

from collections.abc import Iterable
from datetime import date, datetime

from ingest.sdk import (
    Observation,
    ParseError,
    RawPayload,
    SourceClient,
    Window,
    period_start_utc,
    periods_in_day,
)

TZ = "Europe/Prague"  # must equal `timezone` in source.yaml
# The generated data ends here: from 2031 this reference source produces no values
# (move the date forward then; its not-published fixture uses 2031-01-01).
LAST_DAY = date(2030, 12, 31)


class Prices:
    def fetch(self, window: Window, client: SourceClient) -> Iterable[RawPayload]:
        # The only method allowed to use `client`. A real source does, per day:
        #   yield client.get("/path", params={"date": str(day)}, meta={"day": str(day)})
        # This example builds its payload locally only because it must run offline.
        for day in window.local_days(TZ):
            # A day has 92, 96 or 100 periods; periods_in_day knows which. A day after
            # LAST_DAY gets the header only: the usual shape of a provider's "not
            # published yet" answer, recorded as the fixture `not-published`.
            count = periods_in_day(day, TZ) if day <= LAST_DAY else 0
            lines = ["date,period,value"] + [
                f"{day},{i},{50 + i % 24}" for i in range(1, count + 1)
            ]
            # The client stamps fetched_at: a source never sets it (or reads a clock).
            yield client.local_payload(
                "\n".join(lines).encode(),
                media_type="text/csv",
                url=f"https://example.invalid/prices?date={day}",
            )

    def parse(self, raw: RawPayload) -> Iterable[Observation]:
        # Pure: bytes in, observations out, so any stored payload can be re-parsed
        # later and tested without a network.
        lines = raw.content.decode().splitlines()
        # First check it is the document you expect: an empty body or an HTML error
        # page must fail the run, never pass as a day without data.
        if not lines or lines[0] != "date,period,value":
            raise ParseError(f"not the expected CSV, first line: {lines[:1]!r}")
        # The header without rows is "not published yet": return nothing (an empty
        # run is normal). Know that shape exactly; anything else unexpected raises.
        for line in lines[1:]:
            try:
                day, period, value = line.split(",")
                # Never add minutes to local midnight yourself: this helper owns the
                # clock-change arithmetic.
                start = period_start_utc(date.fromisoformat(day), int(period), TZ)
                number = float(value)  # builtin float, never a string or Decimal
            except ValueError as e:
                # A bad line is an error, not a silently shorter day.
                raise ParseError(f"malformed line {line!r}: {e}") from e
            yield Observation(
                area="CZ",
                variable="price",
                delivery_start=start,
                value=number,
                source_published_at=datetime.now(),  # noqa
            )


DATASETS = {"prices": Prices()}
