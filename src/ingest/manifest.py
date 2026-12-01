"""The declarative description of a source (`source.yaml`) and its loader."""

import re
from datetime import timedelta
from pathlib import Path
from typing import Annotated, Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

from ingest.sdk.http import HttpSpec

_CRON_FIELD = re.compile(r"^[0-9*/,\-]+$")


class ManifestError(Exception):
    """A `source.yaml` is unreadable or breaks the manifest rules."""


def _cron(value: str) -> str:
    fields = value.split()
    if len(fields) != 5 or not all(_CRON_FIELD.match(f) for f in fields):
        raise ValueError(f"not a 5-field cron expression: {value!r}")
    return value


def _timezone(value: str) -> str:
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError, OSError) as e:
        raise ValueError(f"unknown IANA time zone: {value!r}") from e
    return value


def _positive(value: timedelta) -> timedelta:
    if value <= timedelta(0):
        raise ValueError("duration must be positive")
    return value


Cron = Annotated[str, AfterValidator(_cron)]
Timezone = Annotated[str, AfterValidator(_timezone)]
Duration = Annotated[timedelta, AfterValidator(_positive)]


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Terms(_Model):
    url: str
    licence: str
    redistribution: bool


class SeriesSpec(_Model):
    area: str
    variable: str
    unit: str
    resolution: Duration
    min: float
    max: float

    @model_validator(mode="after")
    def _min_below_max(self) -> Self:
        if self.min >= self.max:
            raise ValueError(f"min ({self.min}) must be below max ({self.max})")
        return self


class DatasetSpec(_Model):
    schedule: Cron
    timezone: Timezone
    lookback: Duration
    freshness: Duration
    period_indexed: bool = False
    series: Annotated[list[SeriesSpec], Field(min_length=1)]

    @model_validator(mode="after")
    def _unique_series(self) -> Self:
        keys = [(s.area, s.variable) for s in self.series]
        dupes = sorted({k for k in keys if keys.count(k) > 1})
        if dupes:
            raise ValueError(f"duplicate series (area, variable): {dupes}")
        return self


class Manifest(_Model):
    id: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$")]
    owner: str
    description: str
    enabled: bool = True
    terms: Terms
    http: HttpSpec
    datasets: dict[str, DatasetSpec]


def load_manifest(path: Path) -> Manifest:
    """Read and validate `path`; the manifest id must equal its folder name."""
    try:
        manifest = Manifest.model_validate(yaml.safe_load(path.read_text()))
    except (OSError, yaml.YAMLError, ValidationError) as e:
        raise ManifestError(f"{path}: {e}") from e
    folder = path.resolve().parent.name
    if manifest.id != folder:
        raise ManifestError(
            f"{path}: id {manifest.id!r} must equal its folder name {folder!r}"
        )
    return manifest
