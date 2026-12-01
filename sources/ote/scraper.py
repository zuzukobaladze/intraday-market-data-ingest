"""OTE (Czech market operator) public SOAP service: four datasets, one request per
local day (and per auction for IDA), parsed by one shared walker."""

from collections.abc import Iterable, Mapping
from datetime import date

from defusedxml import ElementTree

from ingest.sdk import (
    Observation,
    ParseError,
    RawPayload,
    SourceClient,
    Window,
    period_start_utc,
)

TZ = "Europe/Prague"  # must equal `timezone` in source.yaml
PATH = "/pw-data/services/PublicDataService"
NS = "http://www.ote-cr.cz/schema/service/public"
AUCTIONS = ("IDA1", "IDA2", "IDA3")


def _snake(name: str) -> str:
    out = ""
    for i, ch in enumerate(name):
        if ch.isupper() and i and not name[i - 1].isupper():
            out += "_"
        out += ch.lower()
    return out


class _Dataset:
    """Subclasses set `operation`, `numeric`, `params`; `variable` may be overridden."""

    operation = ""
    numeric: frozenset[str] = frozenset()
    prefix = ""  # makes a generic field name (Price, Volume) stand alone

    def params(self, day: date) -> Iterable[tuple[Mapping[str, str], str]]:
        """Yield (extra request elements in WSDL order, meta label) per request."""
        raise NotImplementedError

    def _envelope(self, day: date, extra: Mapping[str, str]) -> bytes:
        # Element order is fixed by the WSDL: Version, StartDate, EndDate, the rest.
        fields = {
            **{k: v for k, v in extra.items() if k == "Version"},
            "StartDate": str(day),
            "EndDate": str(day),
            **{k: v for k, v in extra.items() if k != "Version"},
        }
        body = "".join(f"<ns:{k}>{v}</ns:{k}>" for k, v in fields.items())
        return (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/"'
            f' xmlns:ns="{NS}"><soapenv:Body><ns:{self.operation}>{body}'
            f"</ns:{self.operation}></soapenv:Body></soapenv:Envelope>"
        ).encode()

    def fetch(self, window: Window, client: SourceClient) -> Iterable[RawPayload]:
        for day in window.local_days(TZ):
            for extra, label in self.params(day):
                yield client.post(
                    PATH,
                    content=self._envelope(day, extra),
                    headers={
                        "Content-Type": "text/xml; charset=utf-8",
                        "SOAPAction": '""',
                    },
                    meta={"day": str(day), "request": label},
                )

    def parse(self, raw: RawPayload) -> Iterable[Observation]:
        try:
            root = ElementTree.fromstring(raw.content)
        except ElementTree.ParseError as e:
            raise ParseError(f"not XML: {e}") from e
        for el in root.iter():
            if el.tag.rpartition("}")[2] == "Fault":
                text = " ".join(t.strip() for t in el.itertext() if t.strip())
                raise ParseError(f"SOAP fault: {text}")
        if root.find(f".//{{{NS}}}Result") is None:
            raise ParseError("no OTE Result element")
        for item in root.iter(f"{{{NS}}}Item"):
            fields = {c.tag.rpartition("}")[2]: (c.text or "").strip() for c in item}
            try:
                if fields["PeriodResolution"] != "PT15M":
                    raise ParseError(
                        f"unexpected resolution {fields['PeriodResolution']}"
                    )
                if "Auction" in fields and fields["Auction"] != raw.meta.get("request"):
                    raise ParseError(f"auction {fields['Auction']} was not requested")
                start = period_start_utc(
                    date.fromisoformat(fields["Date"]), int(fields["PeriodIndex"]), TZ
                )
                for name, text in fields.items():
                    if name in self.numeric and text:
                        yield Observation(
                            area="CZ",
                            variable=self.variable(fields, name),
                            delivery_start=start,
                            value=float(text),
                        )
            except (KeyError, ValueError) as e:
                raise ParseError(f"malformed item {fields!r}: {e!r}") from e

    def variable(self, fields: Mapping[str, str], name: str) -> str:
        return self.prefix + _snake(name)


class IdaPrices(_Dataset):
    operation = "GetIDAPricePeriodE"
    numeric = frozenset({"Price", "Volume"})

    def params(self, day: date) -> Iterable[tuple[Mapping[str, str], str]]:
        for auction in AUCTIONS:
            yield {"Auction": auction, "InEur": "true"}, auction

    def variable(self, fields: Mapping[str, str], name: str) -> str:
        return f"{fields['Auction'].lower()}_{_snake(name)}"


class IntradayContinuous(_Dataset):
    operation = "GetImPricePeriodE"
    numeric = frozenset({"Price", "Volume"})
    prefix = "intraday_continuous_"

    def params(self, day: date) -> Iterable[tuple[Mapping[str, str], str]]:
        yield {}, "all"


class DayaheadPrices(_Dataset):
    operation = "GetDamPricePeriodE"
    numeric = frozenset({"Price", "HourlyPrice", "VolumeTotal"})
    prefix = "dayahead_"

    def params(self, day: date) -> Iterable[tuple[Mapping[str, str], str]]:
        yield {"PeriodResolution": "PT15M"}, "PT15M"


class ImbalanceSettlement(_Dataset):
    operation = "GetImbalanceSettlementPeriodE"
    numeric = frozenset(
        {
            "SystemImbalance",
            "Sum",
            "PositiveImbalance",
            "NegativeImbalance",
            "RoundedImbalance",
            "ReCost",
            "ImbalanceCost",
            "SettlImbalancePrice",
            "SettlCounterImbalancePrice",
            "PriceWARE",
            "PriceRE",
            "PriceWAIM",
            "PriceCurve",
        }
    )

    def params(self, day: date) -> Iterable[tuple[Mapping[str, str], str]]:
        yield {"Version": "0"}, "v0"

    def variable(self, fields: Mapping[str, str], name: str) -> str:
        # "Sum" alone says nothing: it is positive plus absolute negative imbalance.
        return "absolute_imbalance_sum" if name == "Sum" else _snake(name)


DATASETS = {
    "ida_prices": IdaPrices(),
    "intraday_continuous": IntradayContinuous(),
    "dayahead_prices": DayaheadPrices(),
    "imbalance_settlement": ImbalanceSettlement(),
}
