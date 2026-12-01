import itertools
from datetime import UTC, date, datetime, timedelta

import pytest
from hypothesis import given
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
    assert period_start_utc(date(2026, 11, 29), 1, PRG) == datetime(
        2026, 11, 28, 23, 0, tzinfo=UTC
    )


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


@given(st.dates(date(2020, 1, 1), date(2035, 12, 31)))
def test_periods_are_contiguous_and_cover_the_day(day: date) -> None:
    n = periods_in_day(day, PRG)
    starts = [period_start_utc(day, i, PRG) for i in range(1, n + 1)]
    assert all(b - a == timedelta(minutes=15) for a, b in itertools.pairwise(starts))
    assert starts[-1] + timedelta(minutes=15) == period_start_utc(
        day + timedelta(days=1), 1, PRG
    )
