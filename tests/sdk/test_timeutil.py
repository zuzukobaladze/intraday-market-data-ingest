import itertools
from datetime import UTC, date, datetime, timedelta

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from ingest.sdk.timeutil import period_start_utc, periods_in_day

PRG = "Europe/Prague"


def test_normal_day_has_96() -> None:
    assert periods_in_day(date(2026, 11, 29), PRG) == 96


def test_autumn_change_has_100() -> None:
    assert periods_in_day(date(2026, 10, 25), PRG) == 100


def test_spring_change_has_92() -> None:
    assert periods_in_day(date(2026, 3, 29), PRG) == 92


def test_hourly_resolution() -> None:
    assert periods_in_day(date(2026, 10, 25), PRG, timedelta(hours=1)) == 25


def test_first_period_winter() -> None:
    result = period_start_utc(date(2026, 11, 29), 1, PRG)
    assert result == datetime(2026, 11, 28, 23, 0, tzinfo=UTC)
    assert result.utcoffset() == timedelta(0)


def test_first_period_summer() -> None:
    assert period_start_utc(date(2026, 7, 1), 1, PRG) == datetime(
        2026, 6, 30, 22, 0, tzinfo=UTC
    )


def test_autumn_repeated_hour_is_distinct() -> None:
    # Local day starts 00:00 CEST; index 9 is 02:00 CEST, index 13 is the
    # repeated 02:00 (now CET), one real hour later.
    a = period_start_utc(date(2026, 10, 25), 9, PRG)
    b = period_start_utc(date(2026, 10, 25), 13, PRG)
    assert b - a == timedelta(hours=1)


def test_spring_skips_missing_hour() -> None:
    # Index 9 would be 02:00 local, which does not exist; the clock jumps to
    # 03:00 CEST, which is 01:00 UTC.
    assert period_start_utc(date(2026, 3, 29), 9, PRG) == datetime(
        2026, 3, 29, 1, 0, tzinfo=UTC
    )


def test_index_out_of_range() -> None:
    with pytest.raises(ValueError):
        period_start_utc(date(2026, 11, 29), 97, PRG)
    with pytest.raises(ValueError):
        period_start_utc(date(2026, 11, 29), 0, PRG)


def test_index_upper_bound_follows_day_length() -> None:
    assert period_start_utc(date(2026, 10, 25), 100, PRG) is not None
    with pytest.raises(ValueError):
        period_start_utc(date(2026, 10, 25), 101, PRG)
    assert period_start_utc(date(2026, 3, 29), 92, PRG) is not None
    with pytest.raises(ValueError):
        period_start_utc(date(2026, 3, 29), 93, PRG)


def test_autumn_last_period_start() -> None:
    # Day starts 22:00Z on the 24th; index 100 is 99 * 15 min later.
    assert period_start_utc(date(2026, 10, 25), 100, PRG) == datetime(
        2026, 10, 25, 22, 45, tzinfo=UTC
    )


def test_hourly_spring_day_has_23() -> None:
    assert periods_in_day(date(2026, 3, 29), PRG, timedelta(hours=1)) == 23


def test_hourly_period_start_spring() -> None:
    # Day starts 23:00Z on the 28th; index 3 is two hours later.
    assert period_start_utc(date(2026, 3, 29), 3, PRG, timedelta(hours=1)) == datetime(
        2026, 3, 29, 1, 0, tzinfo=UTC
    )


def test_hourly_period_start_autumn() -> None:
    # Day starts 22:00Z on the 24th; index 25 is 24 real hours later.
    assert period_start_utc(
        date(2026, 10, 25), 25, PRG, timedelta(hours=1)
    ) == datetime(2026, 10, 25, 22, 0, tzinfo=UTC)


# Hypothesis rarely draws the ~32 DST days in range, so pin them.
@example(date(2026, 3, 28))
@example(date(2026, 3, 29))
@example(date(2026, 10, 24))
@example(date(2026, 10, 25))
@given(st.dates(date(2020, 1, 1), date(2035, 12, 31)))
def test_periods_are_contiguous_and_cover_the_day(day: date) -> None:
    n = periods_in_day(day, PRG)
    starts = [period_start_utc(day, i, PRG) for i in range(1, n + 1)]
    assert all(b - a == timedelta(minutes=15) for a, b in itertools.pairwise(starts))
    assert starts[-1] + timedelta(minutes=15) == period_start_utc(
        day + timedelta(days=1), 1, PRG
    )


@pytest.mark.parametrize("resolution", [timedelta(0), timedelta(minutes=-15)])
def test_non_positive_resolution_raises(resolution: timedelta) -> None:
    with pytest.raises(ValueError):
        periods_in_day(date(2026, 11, 29), PRG, resolution)
    with pytest.raises(ValueError):
        period_start_utc(date(2026, 11, 29), 1, PRG, resolution)
