"""`ingest record`: capture a live response as a fixture. The only place a contributor's
command uses the network, and only through the platform's client."""

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from ingest.devtools.fixtures import (
    MAX_FIXTURE_BYTES,
    AuthoringError,
    FetchFailed,
    check_name,
    fixture_dir,
    write_fixture,
)
from ingest.registry import LoadedSource
from ingest.sdk import FetchError, SourceClient, Window


def _midnight(day: date, tz: str) -> datetime:
    return datetime.combine(day, time.min, tzinfo=ZoneInfo(tz)).astimezone(UTC)


def record(
    source: LoadedSource, dataset: str, day: date, name: str, client: SourceClient
) -> list[str]:
    """Fetch the local day `day` and store each payload; return the fixture names."""
    check_name(name)
    tz = source.manifest.datasets[dataset].timezone
    window = Window(
        start=_midnight(day, tz), end=_midnight(day + timedelta(days=1), tz)
    )
    sid = source.manifest.id
    try:
        payloads = list(source.datasets[dataset].fetch(window, client))
    except NotImplementedError as e:
        raise FetchFailed(f"write fetch in sources/{sid}/scraper.py first") from e
    except FetchError as e:
        raise FetchFailed(f"fetch failed: {e}") from e
    if not payloads:
        raise AuthoringError(f"fetch returned no payloads for {day}; try another date")
    names = [name if i == 0 else f"{name}-{i + 1}" for i in range(len(payloads))]
    for n, p in zip(names, payloads, strict=True):
        if len(p.content) > MAX_FIXTURE_BYTES:
            raise AuthoringError(
                f"payload for '{n}' is {len(p.content)} bytes, over the "
                f"{MAX_FIXTURE_BYTES} byte limit. Make fetch request a narrower slice "
                "(one area or variable, or a shorter time range), then record again."
            )
        if (fixture_dir(source.path, dataset) / f"{n}.raw").exists():
            raise AuthoringError(f"fixture '{n}' already exists; pick another --name")
    for n, p in zip(names, payloads, strict=True):
        write_fixture(source.path, dataset, n, p, day)
    return names
