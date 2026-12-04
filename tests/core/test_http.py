import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from ingest.sdk import FetchError, HttpSpec, SourceClient
from ingest.sdk.http import HttpAuth, MissingSecret

TOKEN = "s3cr3t-token"


class Clock:
    """A fake clock whose `sleep` advances `now` and records the wait."""

    def __init__(self) -> None:
        self.t = datetime(2026, 1, 1, tzinfo=UTC)
        self.sleeps: list[float] = []

    def now(self) -> datetime:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.t += timedelta(seconds=seconds)


def make(
    handler: Callable[[httpx.Request], httpx.Response],
    clock: Clock,
    *,
    rate: int = 6000,
    auth: HttpAuth | None = None,
    secret_params: list[str] | None = None,
    environ: dict[str, str] | None = None,
    not_published_status: list[int] | None = None,
) -> SourceClient:
    spec = HttpSpec(
        base_url="https://api.example.com/v1",
        rate_limit_per_minute=rate,
        auth=auth,
        secret_params=secret_params or [],
        not_published_status=not_published_status or [],
    )
    return SourceClient(
        spec,
        transport=httpx.MockTransport(handler),
        sleep=clock.sleep,
        now=clock.now,
        environ=environ if environ is not None else {},
    )


def sequence(
    *responses: httpx.Response | Exception,
) -> Callable[[httpx.Request], httpx.Response]:
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    return handler


def test_retries_then_succeeds() -> None:
    clock = Clock()
    handler = sequence(
        httpx.Response(503), httpx.Response(503), httpx.Response(200, content=b"ok")
    )
    payload = make(handler, clock).get("/x")
    assert payload.content == b"ok"
    assert payload.status == 200
    assert clock.sleeps == [1, 2]
    assert payload.fetched_at == clock.t


def test_retries_transport_errors() -> None:
    clock = Clock()
    handler = sequence(httpx.ConnectError("boom"), httpx.Response(200))
    assert make(handler, clock).get("/x").status == 200
    assert clock.sleeps == [1]


def test_honours_retry_after_when_larger() -> None:
    clock = Clock()
    handler = sequence(
        httpx.Response(429, headers={"Retry-After": "7"}), httpx.Response(200)
    )
    make(handler, clock).get("/x")
    assert clock.sleeps == [7]


def test_retry_after_is_capped_and_http_date_ignored() -> None:
    clock = Clock()
    handler = sequence(
        httpx.Response(429, headers={"Retry-After": "86400"}),
        httpx.Response(429, headers={"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}),
        httpx.Response(200),
    )
    make(handler, clock).get("/x")
    assert clock.sleeps == [60, 2]


def test_client_error_is_not_retried() -> None:
    clock = Clock()
    handler = sequence(httpx.Response(404))
    with pytest.raises(FetchError, match="404"):
        make(handler, clock).get("/x")
    assert clock.sleeps == []


def test_declared_not_published_status_is_returned_without_retry() -> None:
    clock = Clock()
    body = b"no content available"
    handler = sequence(httpx.Response(404, content=body), httpx.Response(410))
    client = make(handler, clock, not_published_status=[404])
    payload = client.get("/x")
    assert (payload.status, payload.content) == (404, body)
    assert clock.sleeps == []
    with pytest.raises(FetchError, match="410"):  # an undeclared 4xx still fails
        client.get("/x")


def test_exhausted_retries_raise() -> None:
    clock = Clock()
    handler = sequence(*[httpx.Response(500) for _ in range(4)])
    with pytest.raises(FetchError, match="500"):
        make(handler, clock).get("/x")
    assert clock.sleeps == [1, 2, 4]


def test_exhausted_transport_errors_name_the_error_class() -> None:
    clock = Clock()
    handler = sequence(*[httpx.ReadTimeout("slow") for _ in range(4)])
    with pytest.raises(FetchError, match="ReadTimeout"):
        make(handler, clock).get("/x")


def test_rate_limit_spaces_requests() -> None:
    clock = Clock()
    client = make(sequence(httpx.Response(200), httpx.Response(200)), clock, rate=30)
    client.get("/a")
    client.get("/b")
    assert clock.sleeps == [2]


def test_query_auth_is_sent_but_redacted() -> None:
    clock = Clock()
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    auth = HttpAuth(kind="query", name="token", secret_env="INGEST_SECRET_API_TOKEN")
    client = make(handler, clock, auth=auth, environ={"INGEST_SECRET_API_TOKEN": TOKEN})
    payload = client.get("/x", params={"day": "2026-01-01"})
    assert seen[0].url.params["token"] == TOKEN
    assert TOKEN not in payload.url
    assert "token=REDACTED" in payload.url
    assert "day=2026-01-01" in payload.url


def test_header_auth_is_sent_and_not_in_url() -> None:
    clock = Clock()
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    auth = HttpAuth(
        kind="header", name="X-Api-Key", secret_env="INGEST_SECRET_API_TOKEN"
    )
    payload = make(
        handler, clock, auth=auth, environ={"INGEST_SECRET_API_TOKEN": TOKEN}
    ).get("/x")
    assert seen[0].headers["X-Api-Key"] == TOKEN
    assert TOKEN not in payload.url


def test_secret_params_are_redacted() -> None:
    clock = Clock()
    client = make(sequence(httpx.Response(200)), clock, secret_params=["key"])
    payload = client.get("/x", params={"key": TOKEN, "q": "1"})
    assert TOKEN not in payload.url
    assert "key=REDACTED" in payload.url
    assert "q=1" in payload.url


def test_missing_secret_env_raises_without_request() -> None:
    clock = Clock()
    auth = HttpAuth(kind="query", name="token", secret_env="INGEST_SECRET_API_TOKEN")
    client = make(sequence(), clock, auth=auth)
    # MissingSecret: a FetchError the runner treats as deterministic (exit 3).
    with pytest.raises(MissingSecret, match="INGEST_SECRET_API_TOKEN"):
        client.get("/x")


def test_media_type_drops_parameters() -> None:
    clock = Clock()
    response = httpx.Response(200, headers={"Content-Type": "text/csv; charset=utf-8"})
    assert make(sequence(response), clock).get("/x").media_type == "text/csv"
    assert make(sequence(httpx.Response(200)), clock).get("/x").media_type == ""


def test_meta_is_carried_and_user_agent_sent() -> None:
    clock = Clock()
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    payload = make(handler, clock).get("/x", meta={"day": "2026-01-01"})
    assert payload.meta == {"day": "2026-01-01"}
    assert seen[0].headers["User-Agent"].startswith("intraday-ingest/")


def test_post_sends_body() -> None:
    clock = Clock()
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    with make(handler, clock) as client:
        client.post("/q", content=b"<xml/>", headers={"Content-Type": "text/xml"})
    assert seen[0].method == "POST"
    assert seen[0].content == b"<xml/>"


def test_fetch_error_text_never_contains_the_secret() -> None:
    clock = Clock()
    auth = HttpAuth(kind="query", name="token", secret_env="INGEST_SECRET_API_TOKEN")
    client = make(
        sequence(httpx.Response(403)),
        clock,
        auth=auth,
        environ={"INGEST_SECRET_API_TOKEN": TOKEN},
    )
    with pytest.raises(FetchError) as info:
        client.get("/x")
    assert TOKEN not in str(info.value)
    assert "REDACTED" in str(info.value)


def _ok(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200)


@pytest.mark.parametrize("kind", ["query", "header", "secret_params"])
def test_secret_never_reaches_logs(kind: str, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, logger="httpx")
    caplog.set_level(logging.DEBUG, logger="httpcore")
    env = {"INGEST_SECRET_API_TOKEN": TOKEN}
    if kind == "secret_params":
        client = make(_ok, Clock(), secret_params=["key"])
    else:
        auth = HttpAuth(
            kind="query" if kind == "query" else "header",
            name="k",
            secret_env="INGEST_SECRET_API_TOKEN",
        )
        client = make(_ok, Clock(), auth=auth, environ=env)
    client.get("/x", params={"key": TOKEN})
    assert TOKEN not in caplog.text


@pytest.mark.parametrize("path", ["https://evil.test/x", "//evil.test/x", "http:x"])
def test_absolute_path_is_rejected_before_any_request(path: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("request must not be sent")

    with pytest.raises(FetchError, match="path"):
        make(handler, Clock()).get(path)


def test_redaction_is_case_insensitive() -> None:
    auth = HttpAuth(kind="query", name="Token", secret_env="INGEST_SECRET_API_TOKEN")
    client = make(
        _ok,
        Clock(),
        auth=auth,
        secret_params=["key"],
        environ={"INGEST_SECRET_API_TOKEN": TOKEN},
    )
    payload = client.get("/x", params={"KEY": "S2", "token": "S3"})
    assert "S2" not in payload.url
    assert "S3" not in payload.url
    assert TOKEN not in payload.url


def test_redirect_raises_without_retry() -> None:
    clock = Clock()
    handler = sequence(httpx.Response(302, headers={"Location": "https://evil.test/"}))
    with pytest.raises(FetchError, match="302"):
        make(handler, clock).get("/x")
    assert clock.sleeps == []


def test_other_http_errors_become_fetch_error_without_retry() -> None:
    clock = Clock()
    with pytest.raises(FetchError, match="DecodingError"):
        make(sequence(httpx.DecodingError("bad gzip")), clock).get("/x")
    assert clock.sleeps == []


def test_absurd_retry_after_is_ignored() -> None:
    clock = Clock()
    handler = sequence(
        httpx.Response(429, headers={"Retry-After": "9" * 5000}), httpx.Response(200)
    )
    make(handler, clock).get("/x")
    assert clock.sleeps == [1]


def test_caller_headers_cannot_override_user_agent_or_auth() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    auth = HttpAuth(
        kind="header", name="X-Api-Key", secret_env="INGEST_SECRET_API_TOKEN"
    )
    client = make(
        handler, Clock(), auth=auth, environ={"INGEST_SECRET_API_TOKEN": TOKEN}
    )
    client.get(
        "/x", headers={"user-agent": "evil", "x-api-key": "evil", "Accept": "text/csv"}
    )
    assert seen[0].headers["User-Agent"].startswith("intraday-ingest/")
    assert seen[0].headers["X-Api-Key"] == TOKEN
    assert seen[0].headers["Accept"] == "text/csv"


def test_fetched_at_is_stamped_after_the_response_arrives() -> None:
    clock = Clock()
    start = clock.t

    def slow(request: httpx.Request) -> httpx.Response:
        clock.t += timedelta(seconds=7)  # the server takes 7 s to answer
        return httpx.Response(200, content=b"ok")

    assert make(slow, clock).get("/x").fetched_at == start + timedelta(seconds=7)


def test_local_payload_is_stamped_by_the_client_clock() -> None:
    clock = Clock()
    p = make(sequence(), clock).local_payload(
        b"a,b", media_type="text/csv", url="https://example.invalid/x", meta={"d": "1"}
    )
    assert (p.content, p.media_type, p.status, p.meta) == (
        b"a,b",
        "text/csv",
        200,
        {"d": "1"},
    )
    assert p.fetched_at == clock.t
