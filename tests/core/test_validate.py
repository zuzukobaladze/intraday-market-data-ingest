from datetime import UTC, datetime, timedelta

import pytest

from ingest.manifest import DatasetSpec
from ingest.sdk import Observation
from ingest.validate import ValidationFailed, validate

SPEC = DatasetSpec.model_validate(
    {
        "schedule": "*/5 * * * *",
        "timezone": "UTC",
        "lookback": "PT1H",
        "freshness": "PT1H",
        "period_indexed": False,
        "series": [
            {
                "area": "CZ",
                "variable": "price",
                "unit": "EUR",
                "resolution": "PT15M",
                "min": 0,
                "max": 10,
            }
        ],
    }
)
D0 = datetime(2026, 1, 2, tzinfo=UTC)


def obs(
    value: float | None = 5.0,
    at: datetime = D0,
    area: str = "CZ",
    variable: str = "price",
) -> Observation:
    return Observation(area=area, variable=variable, delivery_start=at, value=value)


def reasons(*rows: Observation) -> list[str]:
    with pytest.raises(ValidationFailed) as e:
        validate(rows, SPEC)
    return e.value.reasons


def test_valid_rows_are_returned_as_a_list() -> None:
    rows = [
        obs(0.0),
        obs(10.0, D0 + timedelta(minutes=15)),
        obs(None, D0 + timedelta(minutes=30)),
    ]
    assert validate(iter(rows), SPEC) == rows


def test_undeclared_series() -> None:
    (r,) = reasons(obs(area="DE"))
    assert "DE" in r
    assert "price" in r
    assert "2026-01-02" in r


def test_value_out_of_bounds() -> None:
    assert len(reasons(obs(10.5))) == 1
    assert len(reasons(obs(-0.1))) == 1


def test_duplicate_key() -> None:
    (r,) = reasons(obs(1.0), obs(2.0))
    assert "duplicate" in r


def test_misaligned_delivery_start() -> None:
    (r,) = reasons(obs(at=D0 + timedelta(minutes=7)))
    assert "aligned" in r


def test_all_reasons_are_reported_together() -> None:
    found = reasons(
        obs(area="DE"),
        obs(99.0),
        obs(1.0, D0 + timedelta(minutes=1)),
        obs(1.0, D0 + timedelta(minutes=15)),
        obs(1.0, D0 + timedelta(minutes=15)),
    )
    assert len(found) == 4


def test_published_after_the_fetch_is_rejected_as_look_ahead() -> None:
    fetched = D0 - timedelta(hours=1)
    row = Observation(
        area="CZ",
        variable="price",
        delivery_start=D0,
        value=1.0,
        source_published_at=fetched + timedelta(seconds=1),
    )
    with pytest.raises(ValidationFailed, match=r"source_published_at.*after"):
        validate([row], SPEC, fetched_at=fetched)
    ok = row.model_copy(update={"source_published_at": fetched})
    assert validate([ok], SPEC, fetched_at=fetched) == [ok]
