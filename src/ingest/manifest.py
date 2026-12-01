"""The declarative description of a source (`source.yaml`) and its loader."""

import re
from collections.abc import Hashable
from datetime import timedelta
from pathlib import Path
from typing import Annotated, Any, Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from ingest.sdk.http import HttpSpec, HttpUrl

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


def _non_negative(value: timedelta) -> timedelta:
    if value < timedelta(0):
        raise ValueError("duration must be non-negative")
    return value


Cron = Annotated[str, AfterValidator(_cron)]
Timezone = Annotated[str, AfterValidator(_timezone)]
Duration = Annotated[timedelta, AfterValidator(_positive)]
NonNegativeDuration = Annotated[timedelta, AfterValidator(_non_negative)]
Identifier = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$")]
Text = Annotated[str, Field(min_length=1)]
Bound = Annotated[float, Field(allow_inf_nan=False)]


class _UniqueKeyLoader(yaml.SafeLoader):
    def construct_mapping(
        self, node: yaml.MappingNode, deep: bool = False
    ) -> dict[Hashable, Any]:
        seen: set[Any] = set()
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=True)
            # Unhashable keys are left for super() to reject as a YAMLError.
            if isinstance(key, Hashable) and key in seen:
                line = key_node.start_mark.line + 1
                raise yaml.YAMLError(f"duplicate key {key!r} (line {line})")
            if isinstance(key, Hashable):
                seen.add(key)
        return super().construct_mapping(node, deep)


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Terms(_Model):
    url: HttpUrl
    licence: Text
    redistribution: bool


class SeriesSpec(_Model):
    area: Text
    variable: Text
    unit: Text
    resolution: Duration
    min: Bound
    max: Bound

    @field_validator("resolution")
    @classmethod
    def _at_most_an_hour(cls, value: timedelta) -> timedelta:
        # Validation aligns periods to the UTC epoch, wrong for local daily periods.
        if value > timedelta(hours=1):
            raise ValueError("resolutions above PT1H are not supported yet")
        return value

    @field_validator("area", "variable", "unit", mode="before")
    @classmethod
    def _not_a_yaml_boolean(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError(
                "YAML reads NO, ON, YES and OFF as true/false: quote it, "
                'e.g. area: "NO"'
            )
        return value

    @model_validator(mode="after")
    def _min_below_max(self) -> Self:
        if self.min >= self.max:
            raise ValueError(f"min ({self.min}) must be below max ({self.max})")
        return self


class DatasetSpec(_Model):
    schedule: Cron
    timezone: Timezone
    lookback: Duration
    # Data may describe future periods; the scheduled window reaches this far ahead.
    lookahead: NonNegativeDuration = timedelta(0)
    freshness: Duration
    # Required: leaving it out silently skipped the clock-change fixture check.
    period_indexed: bool
    series: Annotated[list[SeriesSpec], Field(min_length=1)]

    @model_validator(mode="after")
    def _unique_series(self) -> Self:
        keys = [(s.area, s.variable) for s in self.series]
        dupes = sorted({k for k in keys if keys.count(k) > 1})
        if dupes:
            raise ValueError(f"duplicate series (area, variable): {dupes}")
        return self


class Manifest(_Model):
    id: Identifier
    owner: Text
    description: str
    enabled: bool = True
    terms: Terms
    http: HttpSpec
    datasets: dict[Identifier, DatasetSpec]


def load_manifest(path: Path) -> Manifest:
    """Read and validate `path`; the manifest id must equal its folder name."""
    try:
        text = path.read_text(encoding="utf-8")
        # SafeLoader subclass: still safe loading, plus duplicate-key rejection.
        manifest = Manifest.model_validate(yaml.load(text, Loader=_UniqueKeyLoader))
    except (OSError, UnicodeDecodeError, yaml.YAMLError, ValidationError) as e:
        raise ManifestError(f"{path}: {e}") from e
    folder = path.resolve().parent.name
    if manifest.id != folder:
        raise ManifestError(
            f"{path}: id {manifest.id!r} must equal its folder name {folder!r}"
        )
    return manifest
