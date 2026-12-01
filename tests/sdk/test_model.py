from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any

import pytest
from pydantic import ValidationError

from ingest.sdk import (
    Dataset,
    Observation,
    RawPayload,
    Window,
    period_start_utc,
    periods_in_day,
)

T0 = datetime(2026, 10, 25, 0, 0, tzinfo=UTC)


def make_obs(**overrides: Any) -> Observation:
    fields: dict[str, Any] = {
        "area": "CZ",
        "variable": "price",
        "delivery_start": T0,
        "value": 1.5,
    }
    fields.update(overrides)
    return Observation(**fields)


def make_raw(**overrides: Any) -> RawPayload:
    fields: dict[str, Any] = {
        "content": b"{}",
        "media_type": "application/json",
        "url": "https://example.test/data",
        "status": 200,
        "fetched_at": T0,
    }
    fields.update(overrides)
    return RawPayload(**fields)


def test_sdk_reexports_time_helpers() -> None:
    assert periods_in_day(date(2026, 11, 29), "Europe/Prague") == 96
    assert period_start_utc(date(2026, 11, 29), 1, "Europe/Prague") == datetime(
        2026, 11, 28, 23, 0, tzinfo=UTC
    )


def test_observation_naive_delivery_start_raises() -> None:
    with pytest.raises(ValidationError):
        make_obs(delivery_start=datetime(2026, 10, 25, 0, 0))  # noqa: DTZ001


def test_observation_naive_published_at_raises() -> None:
    with pytest.raises(ValidationError):
        make_obs(source_published_at=datetime(2026, 10, 25, 0, 0))  # noqa: DTZ001


def test_observation_normalises_offset_to_utc() -> None:
    plus1 = datetime(2026, 10, 25, 1, 0, tzinfo=timezone(timedelta(hours=1)))
    obs = make_obs(delivery_start=plus1, source_published_at=plus1)
    assert obs.delivery_start == T0
    assert obs.delivery_start.utcoffset() == timedelta(0)
    assert obs.source_published_at == T0
    assert obs.source_published_at is not None
    assert obs.source_published_at.utcoffset() == timedelta(0)


def test_observation_value_nan_raises() -> None:
    with pytest.raises(ValidationError):
        make_obs(value=float("nan"))


def test_observation_value_infinity_raises() -> None:
    with pytest.raises(ValidationError):
        make_obs(value=float("inf"))


def test_observation_value_none_accepted() -> None:
    assert make_obs(value=None).value is None


def test_observation_published_at_defaults_to_none() -> None:
    assert make_obs().source_published_at is None


def test_observation_is_hashable() -> None:
    assert hash(make_obs()) == hash(make_obs())
    assert len({make_obs(), make_obs()}) == 1


def test_observation_is_immutable() -> None:
    obs = make_obs()
    with pytest.raises(ValidationError):
        setattr(obs, "value", 2.0)  # noqa: B010


def test_raw_payload_is_frozen() -> None:
    raw = make_raw()
    with pytest.raises(ValidationError):
        setattr(raw, "status", 500)  # noqa: B010


def test_raw_payload_naive_fetched_at_raises() -> None:
    with pytest.raises(ValidationError):
        make_raw(fetched_at=datetime(2026, 10, 25, 0, 0))  # noqa: DTZ001


def test_raw_payload_meta_defaults_to_empty() -> None:
    assert make_raw().meta == {}


def test_window_start_equal_end_raises() -> None:
    with pytest.raises(ValidationError):
        Window(start=T0, end=T0)


def test_window_start_after_end_raises() -> None:
    with pytest.raises(ValidationError):
        Window(start=T0 + timedelta(hours=1), end=T0)


def test_window_naive_raises() -> None:
    with pytest.raises(ValidationError):
        Window(start=datetime(2026, 10, 25), end=T0 + timedelta(hours=1))  # noqa: DTZ001


def test_window_is_frozen() -> None:
    w = Window(start=T0, end=T0 + timedelta(hours=1))
    with pytest.raises(ValidationError):
        setattr(w, "end", T0 + timedelta(hours=2))  # noqa: B010


def test_window_naive_end_raises() -> None:
    with pytest.raises(ValidationError):
        Window(start=T0, end=datetime(2026, 10, 26))  # noqa: DTZ001


def test_window_inside_one_local_day() -> None:
    w = Window(
        start=datetime(2026, 11, 29, 9, 0, tzinfo=UTC),
        end=datetime(2026, 11, 29, 10, 0, tzinfo=UTC),
    )
    assert w.local_days("Europe/Prague") == [date(2026, 11, 29)]


def test_window_local_days_covers_dst_day() -> None:
    # 22:00Z on the 24th is local midnight (CEST); 23:00Z on the 25th is local
    # midnight (CET) after the 25-hour day, so only the 25th is touched.
    w = Window(
        start=datetime(2026, 10, 24, 22, 0, tzinfo=UTC),
        end=datetime(2026, 10, 25, 23, 0, tzinfo=UTC),
    )
    assert w.local_days("Europe/Prague") == [date(2026, 10, 25)]


def test_window_ending_at_local_midnight_excludes_next_day() -> None:
    w = Window(
        start=datetime(2026, 11, 28, 23, 0, tzinfo=UTC),
        end=datetime(2026, 11, 29, 23, 0, tzinfo=UTC),
    )
    assert w.local_days("Europe/Prague") == [date(2026, 11, 29)]


def test_window_spanning_several_days_lists_each_local_day() -> None:
    w = Window(
        start=datetime(2026, 11, 28, 12, 0, tzinfo=UTC),
        end=datetime(2026, 11, 30, 12, 0, tzinfo=UTC),
    )
    assert w.local_days("Europe/Prague") == [
        date(2026, 11, 28),
        date(2026, 11, 29),
        date(2026, 11, 30),
    ]


class _MinimalDataset:
    def fetch(self, window: Window, client: object) -> Iterable[RawPayload]:
        return []

    def parse(self, raw: RawPayload) -> Iterable[Observation]:
        return [make_obs()]


def test_dataset_protocol_accepts_matching_class() -> None:
    # mypy checks the structural match; at runtime just exercise it.
    ds: Dataset = _MinimalDataset()
    assert list(ds.parse(make_raw())) == [make_obs()]


def test_observation_value_numeric_string_raises() -> None:
    with pytest.raises(ValidationError):
        make_obs(value="1.5")


def test_observation_value_bool_raises() -> None:
    with pytest.raises(ValidationError):
        make_obs(value=True)


def test_observation_value_int_accepted_as_float() -> None:
    assert make_obs(value=3).value == 3.0


def test_raw_payload_status_bool_raises() -> None:
    with pytest.raises(ValidationError):
        make_raw(status=True)


def test_raw_payload_status_string_raises() -> None:
    with pytest.raises(ValidationError):
        make_raw(status="200")
