"""Convert market period indices to UTC instants.

Markets number the periods of a *local* day (1-based), but a local day is 23,
24 or 25 hours long around daylight-saving changes. We find the day's start
and end in UTC and do all arithmetic there, where every hour has equal length.
"""

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

DEFAULT_RESOLUTION = timedelta(minutes=15)


def local_midnight_utc(day: date, tz: str) -> datetime:
    """UTC instant of local midnight at the start of `day` in `tz`."""
    return datetime.combine(day, time.min, tzinfo=ZoneInfo(tz)).astimezone(UTC)


def periods_in_day(
    day: date, tz: str, resolution: timedelta = DEFAULT_RESOLUTION
) -> int:
    """Number of periods in the local calendar day `day` (e.g. 92, 96 or 100)."""
    # Also guards period_start_utc, which calls this first.
    if resolution <= timedelta(0):
        raise ValueError(f"resolution must be positive, got {resolution}")
    day_start = local_midnight_utc(day, tz)
    next_day_start = local_midnight_utc(day + timedelta(days=1), tz)
    return (next_day_start - day_start) // resolution


def period_start_utc(
    day: date, index: int, tz: str, resolution: timedelta = DEFAULT_RESOLUTION
) -> datetime:
    """UTC start of the `index`-th period (1-based) of the local day `day`."""
    count = periods_in_day(day, tz, resolution)
    if not 1 <= index <= count:
        raise ValueError(f"period index {index} outside 1..{count} on {day}")
    return local_midnight_utc(day, tz) + (index - 1) * resolution
