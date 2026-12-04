"""HTTP client for sources."""

import logging
import os
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from importlib.metadata import version
from types import TracebackType
from typing import Annotated, Literal, Self
from urllib.parse import urlsplit

import httpx
from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from ingest.sdk.model import RawPayload

_ATTEMPTS = 4
_MAX_WAIT = 60.0
_REDACTED = "REDACTED"


# httpx logs every request URL at INFO, query-string secrets included. Drop sub-WARNING
# records from these two loggers (process-wide; child loggers such as httpcore.http11
# are not covered, but they log no URLs or header values).
class _DropBelowWarning(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return record.levelno >= logging.WARNING


for _name in ("httpx", "httpcore"):
    logging.getLogger(_name).addFilter(_DropBelowWarning())


def _http_url(value: str) -> str:
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError(f"must be an http:// or https:// URL: {value!r}")
    return value


HttpUrl = Annotated[str, AfterValidator(_http_url)]


def _not_published_status(value: int) -> int:
    if not 400 <= value < 500:
        raise ValueError(
            f"{value} is not a 4xx status: only a client error with a fixed, non-empty "
            "body can mean 'not published yet'; other statuses are failures or retried"
        )
    if value in (401, 403, 429):
        raise ValueError(
            f"{value} never means 'not published yet': 401 and 403 mean the request "
            "was refused, 429 means too many requests"
        )
    return value


NotPublishedStatus = Annotated[int, AfterValidator(_not_published_status)]


class HttpAuth(BaseModel):
    """Where a source's credential goes; its value is read from `secret_env`."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["query", "header"]
    name: str
    # Only variables made for sources: never DATABASE_URL or another platform secret.
    secret_env: Annotated[str, Field(pattern=r"^INGEST_SECRET_[A-Z0-9_]+$")]


class HttpSpec(BaseModel):
    """How the platform may talk to a source's server."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    base_url: HttpUrl
    rate_limit_per_minute: int = Field(gt=0)
    auth: HttpAuth | None = None
    secret_params: list[str] = []
    # Statuses the provider answers for a period without data (e.g. 404 and a fixed
    # body): returned as payloads for `parse` to judge, never retried.
    not_published_status: list[NotPublishedStatus] = []


class FetchError(Exception):
    """A request failed for good; the message never contains a secret."""


class MissingSecret(FetchError):
    """The source's credential variable is not set: a retry cannot fix it."""


def _utc_now() -> datetime:
    return datetime.now(UTC)


class SourceClient:
    """The HTTP client handed to `Dataset.fetch`: polite, retrying, secret-safe."""

    def __init__(
        self,
        http: HttpSpec,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        now: Callable[[], datetime] = _utc_now,
        environ: Mapping[str, str] = os.environ,
    ) -> None:
        self._spec = http
        self._sleep = sleep
        self._now = now
        self._environ = environ
        self._last_start: datetime | None = None
        self._client = httpx.Client(
            base_url=http.base_url,
            transport=transport,
            timeout=30.0,
            headers={"User-Agent": f"intraday-ingest/{version('ingest')}"},
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def get(
        self,
        path: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        meta: Mapping[str, str] | None = None,
    ) -> RawPayload:
        return self._request("GET", path, params, headers, None, meta)

    def post(
        self,
        path: str,
        *,
        content: bytes,
        headers: Mapping[str, str] | None = None,
        meta: Mapping[str, str] | None = None,
    ) -> RawPayload:
        return self._request("POST", path, None, headers, content, meta)

    def local_payload(
        self,
        content: bytes,
        *,
        media_type: str,
        url: str,
        meta: Mapping[str, str] | None = None,
    ) -> RawPayload:
        """A payload built without a request (offline sources), stamped by the client.

        `fetched_at` always comes from the platform's clock, never from source code.
        """
        return RawPayload(
            content=content,
            media_type=media_type,
            url=url,
            status=200,
            fetched_at=self._now(),
            meta=dict(meta or {}),
        )

    def _request(
        self,
        method: str,
        path: str,
        params: Mapping[str, str] | None,
        headers: Mapping[str, str] | None,
        content: bytes | None,
        meta: Mapping[str, str] | None,
    ) -> RawPayload:
        parts = urlsplit(path)
        if parts.scheme or parts.netloc or path.startswith("//"):
            raise FetchError("path must be relative to the source's base_url")
        query = dict(params or {})
        auth = self._spec.auth
        # Callers may not override the identifying User-Agent or the auth header.
        reserved = {"user-agent"} | ({auth.name.lower()} if auth else set())
        send_headers = {
            k: v for k, v in (headers or {}).items() if k.lower() not in reserved
        }
        secret_names = {n.lower() for n in self._spec.secret_params}
        if auth is not None:
            if auth.secret_env not in self._environ:
                raise MissingSecret(
                    f"environment variable {auth.secret_env} is not set"
                )
            secret = self._environ[auth.secret_env]
            if auth.kind == "query":
                query[auth.name] = secret
                secret_names.add(auth.name.lower())
            else:
                send_headers[auth.name] = secret
        shown = {
            k: _REDACTED if k.lower() in secret_names else v for k, v in query.items()
        }
        url = str(self._client.build_request(method, path, params=shown).url)

        wait = 0.0
        for attempt in range(_ATTEMPTS):
            wait = max(wait, self._spacing_gap())
            if wait > 0:
                self._sleep(wait)
            self._last_start = self._now()
            retry_after = 0
            try:
                response = self._client.request(
                    method, path, params=query, headers=send_headers, content=content
                )
            except httpx.TransportError as error:
                outcome = type(error).__name__
            except httpx.HTTPError as error:
                raise FetchError(
                    f"{method} {url} failed: {type(error).__name__}"
                ) from None
            else:
                status = response.status_code
                if status < 300 or status in self._spec.not_published_status:
                    return RawPayload(
                        content=response.content,
                        media_type=response.headers.get("Content-Type", "")
                        .split(";")[0]
                        .strip(),
                        url=url,
                        status=status,
                        # When the response arrived, not when the request started.
                        fetched_at=self._now(),
                        meta=dict(meta or {}),
                    )
                outcome = str(status)
                if status != 429 and status < 500:
                    raise FetchError(f"{method} {url} failed: {outcome}")
                header = response.headers.get("Retry-After", "")
                retry_after = (
                    int(header)
                    if header.isascii() and header.isdecimal() and len(header) <= 6
                    else 0
                )
            wait = min(max(2.0**attempt, retry_after), _MAX_WAIT)
        raise FetchError(f"{method} {url} failed after {_ATTEMPTS} attempts: {outcome}")

    def _spacing_gap(self) -> float:
        if self._last_start is None:
            return 0.0
        interval = 60 / self._spec.rate_limit_per_minute
        return interval - (self._now() - self._last_start).total_seconds()
