"""Fetch and parse for one source. Fill in the two methods; keep the shape.

Rules (checked by `make check`): import only `ingest.sdk` and the standard library
(plus `defusedxml` for XML); no clock, no network except through `client`.
"""

from collections.abc import Iterable

from ingest.sdk import Observation, ParseError, RawPayload, SourceClient, Window


class MyDataset:
    def fetch(self, window: Window, client: SourceClient) -> Iterable[RawPayload]:
        """The only place network access happens, and only through `client`.

        Step 1: request what covers `window` (use window.local_days(tz) if the API
        works per day), e.g. `yield client.get("/path", params={"date": "2026-01-02"})`.
        Keep each response under 64 KB: ask for one day or one area at a time; if a
        whole day is larger, split it by local time range here (`ingest record`
        always fetches one whole local day and writes normal, normal-2, ...).
        """
        raise NotImplementedError("scraper.py: write fetch() using client.get(...)")

    def parse(self, raw: RawPayload) -> Iterable[Observation]:
        """Turn one stored response into observations. Must be pure.

        Step 2: read `raw.content` (bytes) and return one Observation per value, with
        area/variable exactly as declared under `series` in source.yaml.
        - delivery_start must be timezone-aware; for "day + period number" data use
          `period_start_utc(day, index, tz)` from ingest.sdk, which handles 92/100
          period clock-change days.
        - value must be a float, int or None (never a string or Decimal). A value
          that cannot be a real reading (outside the market or physical limits,
          such as -999) and that the provider does not define becomes None, with a
          comment saying why; a value that could be real (such as 0) is stored as
          reported unless the provider defines it as "no value". List every None
          you make under `## Decisions for the reviewer` in the pull request, with
          the provider's definition, or "not defined by the provider" and why it
          cannot be a real reading.
          A period not published yet is emitted as nothing.
        - use, check or name as unused every field of the response; drop nothing
          silently.
        - a "not published yet" answer returns nothing: recognise its exact shape and
          record it for a future day with `ingest record ... --name not-published`.
          If it comes with a status declared in `http.not_published_status`, check
          `raw.status` and the exact body; any other body with that status raises.
        - raise ParseError if the response is an error document: first check that it
          is the document you expect (root element, header line); adapt the check
          below, which turns away an empty body and an HTML error page.
        """
        head = raw.content.lstrip()[:15].lower()
        if not head or head.startswith((b"<!doctype html", b"<html")):
            raise ParseError("empty body or an HTML error page")
        raise NotImplementedError("scraper.py: write parse(), then run ingest golden")


# Step 3: the keys must equal the dataset names in source.yaml.
DATASETS = {"change_me": MyDataset()}
