"""Checks a parsed payload against what its dataset's manifest declares."""

from collections.abc import Iterable
from datetime import UTC, datetime

from ingest.manifest import DatasetSpec
from ingest.sdk import Observation

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


class ValidationFailed(Exception):
    """Every reason the observations were rejected, not just the first."""

    def __init__(self, reasons: list[str]) -> None:
        super().__init__("; ".join(reasons))
        self.reasons = reasons


def validate(
    observations: Iterable[Observation],
    spec: DatasetSpec,
    fetched_at: datetime | None = None,
) -> list[Observation]:
    """Rows that break the manifest are all reported; `fetched_at` is the payload's."""
    series = {(s.area, s.variable): s for s in spec.series}
    rows = list(observations)
    reasons: list[str] = []
    seen: set[tuple[str, str, datetime]] = set()
    for o in rows:
        where = f"{o.area}/{o.variable} at {o.delivery_start.isoformat()}"
        s = series.get((o.area, o.variable))
        if s is None:
            reasons.append(f"{where}: series not declared in the manifest")
            continue
        if (o.value is not None) and not s.min <= o.value <= s.max:
            reasons.append(f"{where}: value {o.value} outside [{s.min}, {s.max}]")
        if (o.delivery_start - _EPOCH) % s.resolution:
            reasons.append(f"{where}: not aligned to the {s.resolution} resolution")
        published = o.source_published_at
        if fetched_at and published and published > fetched_at:
            # A publication time after the fetch would leak into earlier as-of views.
            reasons.append(
                f"{where}: source_published_at {published.isoformat()} is after the "
                f"payload's fetched_at {fetched_at.isoformat()}"
            )
        key = (o.area, o.variable, o.delivery_start)
        if key in seen:
            reasons.append(f"{where}: duplicate observation")
        seen.add(key)
    if reasons:
        raise ValidationFailed(reasons)
    return rows
