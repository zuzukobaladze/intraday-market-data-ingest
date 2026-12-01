"""HTTP client for sources."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class HttpAuth(BaseModel):
    """Where a source's credential goes; its value is read from `secret_env`."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["query", "header"]
    name: str
    secret_env: str


class HttpSpec(BaseModel):
    """How the platform may talk to a source's server."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    base_url: str
    rate_limit_per_minute: int = Field(gt=0)
    auth: HttpAuth | None = None
    secret_params: list[str] = []


class SourceClient:
    """The HTTP client handed to `Dataset.fetch`; implemented in a later task."""
