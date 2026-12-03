"""ČEPS (Czech TSO) public SOAP service CepsData.asmx: current system imbalance and
activated balancing energy per minute, estimated imbalance price per quarter-hour.

The service reads dateFrom/dateTo as local wall-clock times (an offset in the request
is ignored for the data), and dateTo is inclusive. Answers carry local ISO timestamps
with an offset, except the price, which has local "HH:MM-HH:MM" interval labels.
"""

from collections.abc import Iterable, Mapping
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from defusedxml import ElementTree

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
PATH = "/_layouts/CepsData.asmx"
NS = "https://www.ceps.cz/CepsData/"
DATA_NS = "https://www.ceps.cz/CepsData/StructuredData/1.0"
# Fixed local slots of a day: one minute of balancing data is about 120 bytes, so a
# whole day (1,440 items) is over the 64 KB fixture limit; six hours stays under it,
# also on the 25-hour day, whose extra hour falls into the first slot.
SLOT_HOURS = 6


def _envelope(operation: str, fields: Mapping[str, str]) -> bytes:
    body = "".join(f"<{k}>{v}</{k}>" for k, v in fields.items())
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">'
        f'<soap:Body><{operation} xmlns="{NS}">{body}</{operation}></soap:Body>'
        "</soap:Envelope>"
    ).encode()


def _post(
    client: SourceClient, operation: str, fields: Mapping[str, str]
) -> RawPayload:
    return client.post(
        PATH,
        content=_envelope(operation, fields),
        headers={
            "Content-Type": "text/xml; charset=utf-8",
            "SOAPAction": f'"{NS}{operation}"',
        },
        meta={"from": fields["dateFrom"], "to": fields["dateTo"]},
    )


def _local_utc(day: date, hour: int) -> datetime:
    """UTC instant of `hour`:00 local on `day`; hour 24 is the next local midnight."""
    when = datetime.combine(day, time.min, tzinfo=ZoneInfo(TZ))
    return (when + timedelta(days=hour // 24, hours=hour % 24)).astimezone(UTC)


def _read(raw: RawPayload) -> tuple[dict[str, str], str, list[dict[str, str]]]:
    """(series name -> id, information/date_from, item attributes) of the service's
    StructuredData answer, or ParseError for any other document."""
    try:
        doc = ElementTree.fromstring(raw.content)
    except ElementTree.ParseError as e:
        raise ParseError(f"not XML: {e}") from e
    for el in doc.iter():
        if el.tag.rpartition("}")[2] == "Fault":
            text = " ".join(t.strip() for t in el.itertext() if t.strip())
            raise ParseError(f"SOAP fault: {text}")
    root = doc.find(f".//{{{DATA_NS}}}root")
    if root is None or root.find(f"{{{DATA_NS}}}data") is None:
        raise ParseError("no ČEPS StructuredData root with a data element")
    series = {
        s.get("name", ""): s.get("id", "") for s in root.iter(f"{{{DATA_NS}}}serie")
    }
    date_from = root.findtext(f"{{{DATA_NS}}}information/{{{DATA_NS}}}date_from")
    items = [dict(i.attrib) for i in root.iter(f"{{{DATA_NS}}}item")]
    return series, date_from or "", items


class Minutes:
    """A per-minute operation; `columns` maps a series name in the answer to a
    variable. A series name not listed fails the run rather than being dropped."""

    def __init__(
        self,
        operation: str,
        columns: Mapping[str, str],
        extra: Mapping[str, str] | None = None,
    ) -> None:
        self.operation, self.columns, self.extra = operation, columns, extra or {}

    def fetch(self, window: Window, client: SourceClient) -> Iterable[RawPayload]:
        # Whole fixed slots, never cut at the window's edge: a slot boundary is never
        # inside the repeated hour of the autumn clock change, a window edge can be.
        for day in window.local_days(TZ):
            for hour in range(0, 24, SLOT_HOURS):
                start, end = _local_utc(day, hour), _local_utc(day, hour + SLOT_HOURS)
                if start < window.end and end > window.start:
                    last = hour + SLOT_HOURS - 1
                    yield _post(
                        client,
                        self.operation,
                        {
                            "dateFrom": f"{day}T{hour:02}:00:00",
                            "dateTo": f"{day}T{last:02}:59:00",  # inclusive
                            "agregation": "MI",
                            "function": "AVG",
                            **self.extra,
                        },
                    )

    def parse(self, raw: RawPayload) -> Iterable[Observation]:
        series, _, items = _read(raw)
        unknown = sorted(set(series) - set(self.columns))
        if not series or unknown:
            raise ParseError(f"{self.operation}: unexpected series {unknown or series}")
        ids = {id_: self.columns[name] for name, id_ in series.items()}
        for item in items:
            try:
                start = datetime.fromisoformat(item["date"])
                if start.tzinfo is None:
                    raise ValueError("timestamp without an offset")
                values = {ids[k]: float(v) for k, v in sorted(item.items()) if k in ids}
            except (KeyError, ValueError) as e:
                raise ParseError(f"malformed item {item!r}: {e!r}") from e
            for variable, value in values.items():
                yield Observation(
                    area="CZ", variable=variable, delivery_start=start, value=value
                )


class ImbalancePriceEstimate:
    """One request per local day; items are the day's quarter-hours in order, labelled
    by local wall clock (the repeated autumn hour appears twice with the same label)."""

    operation = "OdhadovanaCenaOdchylky"
    column = "Estimated price [Kč/MWh]"

    def fetch(self, window: Window, client: SourceClient) -> Iterable[RawPayload]:
        for day in window.local_days(TZ):
            yield _post(
                client,
                self.operation,
                {"dateFrom": f"{day}T00:00:00", "dateTo": f"{day}T23:59:00"},
            )

    def parse(self, raw: RawPayload) -> Iterable[Observation]:
        names, date_from, items = _read(raw)
        if self.column not in names or "Interval" not in names:
            raise ParseError(f"price answer lacks its series: {sorted(names)}")
        price, label = names[self.column], names["Interval"]
        try:
            day = datetime.fromisoformat(date_from).date()
        except ValueError as e:
            raise ParseError(f"no request day in the answer: {e}") from e
        if len(items) > periods_in_day(day, TZ):
            raise ParseError(f"{len(items)} quarter-hours on {day}")
        zone = ZoneInfo(TZ)
        for index, item in enumerate(items, start=1):
            start = period_start_utc(day, index, TZ)
            try:
                # The label is the only time in the item: check it matches the order.
                if item[label][:5] != f"{start.astimezone(zone):%H:%M}":
                    raise ValueError(f"period {index} expected at another time")
                value = float(item[price])
            except (KeyError, ValueError) as e:
                raise ParseError(f"malformed item {item!r}: {e!r}") from e
            yield Observation(
                area="CZ",
                variable="imbalance_price_estimate",
                delivery_start=start,
                value=value,
            )


DATASETS = {
    "system_imbalance": Minutes(
        "AktualniSystemovaOdchylkaCR",
        {"Aktuální odchylka [MW]": "system_imbalance"},
    ),
    "balancing_energy_activation": Minutes(
        "AktivaceSVRvCR",
        {
            "aFRR+ [MW]": "afrr_up_activation",
            "aFRR- [MW]": "afrr_down_activation",
            "mFRR+ [MW]": "mfrr_up_activation",
            "mFRR- [MW]": "mfrr_down_activation",
            "mFRR5 [MW]": "mfrr5_activation",
        },
        {"param1": "all"},  # the website's "DT type: ALL"
    ),
    "imbalance_price_estimate": ImbalancePriceEstimate(),
}
