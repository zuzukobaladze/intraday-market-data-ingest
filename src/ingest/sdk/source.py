"""The contract a source plugin implements for each dataset it offers."""

from collections.abc import Iterable
from typing import TYPE_CHECKING, Protocol

from ingest.sdk.model import Observation, RawPayload, Window

if TYPE_CHECKING:
    from ingest.sdk.http import SourceClient


class Dataset(Protocol):
    """A source's `scraper.py` exposes `DATASETS: dict[str, Dataset]`."""

    def fetch(self, window: Window, client: "SourceClient") -> Iterable[RawPayload]:
        """Download the raw responses that cover `window`."""
        ...

    def parse(self, raw: RawPayload) -> Iterable[Observation]:
        """Turn one raw response into observations."""
        ...
