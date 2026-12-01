"""The data types that cross the boundary between a source plugin and the platform."""

from datetime import UTC, date, datetime, timedelta
from typing import Annotated
from zoneinfo import ZoneInfo

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)


def _to_utc(value: datetime) -> datetime:
    # One canonical zone, so equal instants compare, hash and store identically.
    return value.astimezone(UTC)


# Rejects naive datetimes (AwareDatetime), then converts to UTC.
UtcDatetime = Annotated[AwareDatetime, AfterValidator(_to_utc)]


class Observation(BaseModel):
    """One value of one variable for one delivery period in one area."""

    model_config = ConfigDict(frozen=True)  # frozen also makes it hashable

    area: str
    variable: str
    delivery_start: UtcDatetime
    # strict: no "1.5" or True slipping through as a number (ints still allowed)
    value: Annotated[float | None, Field(strict=True, allow_inf_nan=False)]
    source_published_at: UtcDatetime | None = None


class RawPayload(BaseModel):
    """An HTTP response exactly as received, kept so it can be parsed again later."""

    # Frozen but not hashable: `meta` is a dict.
    model_config = ConfigDict(frozen=True)

    content: bytes
    media_type: str
    url: str
    status: Annotated[int, Field(strict=True)]
    fetched_at: UtcDatetime
    meta: dict[str, str] = Field(default_factory=dict)


class Window(BaseModel):
    """A half-open time range [start, end)."""

    model_config = ConfigDict(frozen=True)

    start: UtcDatetime
    end: UtcDatetime

    @model_validator(mode="after")
    def _start_before_end(self) -> "Window":
        if self.start >= self.end:
            raise ValueError("start must be before end")
        return self

    def local_days(self, tz: str) -> list[date]:
        """Every calendar day in `tz` that the window touches."""
        zone = ZoneInfo(tz)
        first = self.start.astimezone(zone).date()
        # `end` is exclusive: a window ending at local midnight must not
        # include the day that starts there, so use the last instant inside.
        last = (self.end - timedelta.resolution).astimezone(zone).date()
        return [first + timedelta(days=n) for n in range((last - first).days + 1)]
