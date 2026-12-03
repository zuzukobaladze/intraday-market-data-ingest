import json
import os
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import boto3
import pytest
from botocore.config import Config
from botocore.exceptions import ClientError, ReadTimeoutError

from ingest.rawstore import (
    FsRawStore,
    RawStore,
    RawStoreError,
    S3RawStore,
    from_env,
)
from ingest.sdk import RawPayload

T0 = datetime(2026, 11, 29, 10, 0, tzinfo=UTC)
WIDE = (T0 - timedelta(days=1), T0 + timedelta(days=1))


def payload(at: datetime = T0, content: bytes = b"<a/>") -> RawPayload:
    return RawPayload(
        content=content,
        media_type="application/xml",
        url="https://x.example/p?a=1",
        status=200,
        fetched_at=at,
        meta={"k": "v"},
    )


@dataclass
class Backend:
    """A store plus raw access to what it stored, so tests can inspect and tamper."""

    store: RawStore
    keys: Any  # () -> sorted list of stored keys
    read: Any  # (key) -> bytes
    write: Any  # (key, bytes) -> None
    delete: Any  # (key) -> None


def _fs(tmp_path: Path) -> Backend:
    root = tmp_path / "root"
    return Backend(
        FsRawStore(root),
        lambda: (
            sorted(f.relative_to(root).as_posix() for f in root.rglob("*.*"))
            if root.exists()
            else []
        ),
        lambda k: (root / k).read_bytes(),
        lambda k, b: (root / k).write_bytes(b),
        lambda k: (root / k).unlink(),
    )


def _s3() -> Iterator[Backend]:
    endpoint, bucket = (
        os.environ.get("AWS_ENDPOINT_URL_S3"),
        os.environ.get("INGEST_RAW_S3_BUCKET"),
    )
    if not (endpoint and bucket):
        msg = "AWS_ENDPOINT_URL_S3 / INGEST_RAW_S3_BUCKET not set; see `make s3`"
        if os.environ.get("INGEST_REQUIRE_S3"):
            pytest.fail(msg)
        pytest.skip(msg)
    s3 = boto3.client("s3", config=Config(s3={"addressing_style": "path"}))
    prefix = f"test-{uuid.uuid4().hex}/"

    def keys() -> list[str]:
        out = s3.list_objects_v2(Bucket=bucket, Prefix=prefix).get("Contents", [])
        return sorted(o["Key"][len(prefix) :] for o in out)

    yield Backend(
        S3RawStore(bucket, s3, prefix=prefix),
        keys,
        lambda k: s3.get_object(Bucket=bucket, Key=prefix + k)["Body"].read(),
        lambda k, b: s3.put_object(Bucket=bucket, Key=prefix + k, Body=b),
        lambda k: s3.delete_object(Bucket=bucket, Key=prefix + k),
    )
    # versioned bucket: remove every version and delete marker of this test's keys
    for page in s3.get_paginator("list_object_versions").paginate(
        Bucket=bucket, Prefix=prefix
    ):
        for v in [*page.get("Versions", []), *page.get("DeleteMarkers", [])]:
            s3.delete_object(Bucket=bucket, Key=v["Key"], VersionId=v["VersionId"])


@pytest.fixture(params=["fs", pytest.param("s3", marks=pytest.mark.integration)])
def backend(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Backend]:
    if request.param == "fs":
        yield _fs(tmp_path)
    else:
        yield from _s3()


def test_put_then_list_round_trips_and_returns_reference(backend: Backend) -> None:
    store = backend.store
    ref = store.put("ote", "ida_prices", 42, 0, payload(), kind="scheduled")
    assert ref == "ote/ida_prices/2026/11/29/42-0.raw"
    assert list(store.list("ote", "ida_prices", *WIDE)) == [
        (ref, payload(), "scheduled")
    ]


def test_binary_content_round_trips(backend: Backend) -> None:
    data = bytes(range(256)) + b"\r\n\x00"
    backend.store.put("ote", "d", 1, 0, payload(content=data), kind="scheduled")
    [(_, got, _)] = backend.store.list("ote", "d", *WIDE)
    assert got.content == data


def test_put_twice_keeps_first_bytes(backend: Backend) -> None:
    store = backend.store
    store.put("a", "d", 1, 0, payload(content=b"first"), kind="scheduled")
    with pytest.raises(RawStoreError):
        store.put("a", "d", 1, 0, payload(content=b"second"), kind="scheduled")
    assert [p.content for _, p, _ in store.list("a", "d", *WIDE)] == [b"first"]
    assert backend.keys() == [
        "a/d/2026/11/29/1-0.meta.json",
        "a/d/2026/11/29/1-0.raw",
    ]


def test_sidecar_has_fields_and_sha(backend: Backend) -> None:
    backend.store.put("ote", "d", 1, 0, payload(content=b"abc"), kind="scheduled")
    meta = json.loads(backend.read("ote/d/2026/11/29/1-0.meta.json"))
    assert meta == {
        "fetched_at": "2026-11-29T10:00:00Z",
        "kind": "scheduled",
        "media_type": "application/xml",
        "meta": {"k": "v"},
        "sha256": "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
        "status": 200,
        "url": "https://x.example/p?a=1",
    }


@pytest.mark.parametrize("bad", ["", "A", "a/b", "..", "a b", "1a", "a.b"])
def test_bad_identifiers_rejected_before_touching_storage(
    backend: Backend, bad: str
) -> None:
    store = backend.store
    with pytest.raises(ValueError):
        store.put(bad, "d", 1, 0, payload(), kind="scheduled")
    with pytest.raises(ValueError):
        store.put("s", bad, 1, 0, payload(), kind="scheduled")
    with pytest.raises(ValueError):
        store.list(bad, "d", *WIDE)
    assert backend.keys() == []


@pytest.mark.parametrize(
    "run_id,seq", [(-1, 0), (0, -1), (True, 0), (0, True), (1.5, 0), (0, 1.5)]
)
def test_bad_run_id_or_seq_rejected(backend: Backend, run_id: Any, seq: Any) -> None:
    with pytest.raises(ValueError):
        backend.store.put("s", "d", run_id, seq, payload(), kind="scheduled")
    assert backend.keys() == []


def test_list_is_half_open_and_ordered_by_fetch_time(backend: Backend) -> None:
    store = backend.store
    times = [T0 + timedelta(hours=h) for h in (0, 1, 2, 14)]  # last is next UTC day
    # insert out of order, with run ids that sort opposite to time
    for run, at in zip((1, 2, 3, 4), reversed(times), strict=True):
        store.put("ote", "d", run, 0, payload(at), kind="scheduled")
    got = [p.fetched_at for _, p, _ in store.list("ote", "d", times[0], times[2])]
    assert got == times[:2]  # includes start, excludes end
    got = [
        p.fetched_at
        for _, p, _ in store.list("ote", "d", times[0], times[3] + timedelta(1))
    ]
    assert got == times


def test_list_empty_when_nothing_stored_or_range_empty(backend: Backend) -> None:
    store = backend.store
    assert list(store.list("ote", "d", *WIDE)) == []
    store.put("ote", "d", 1, 0, payload(), kind="scheduled")
    assert list(store.list("ote", "d", T0, T0)) == []


def test_list_rejects_naive_bounds(backend: Backend) -> None:
    with pytest.raises(ValueError):
        backend.store.list("ote", "d", datetime(2026, 1, 1), T0)  # noqa: DTZ001
    with pytest.raises(ValueError):
        backend.store.list("ote", "d", T0, datetime(2026, 1, 2))  # noqa: DTZ001


def test_list_detects_corrupted_content(backend: Backend) -> None:
    backend.store.put("ote", "d", 1, 0, payload(), kind="scheduled")
    backend.write("ote/d/2026/11/29/1-0.raw", b"tampered")
    with pytest.raises(RawStoreError, match="sha256"):
        list(backend.store.list("ote", "d", *WIDE))


def test_list_detects_missing_sidecar(backend: Backend) -> None:
    backend.store.put("ote", "d", 1, 0, payload(), kind="scheduled")
    backend.delete("ote/d/2026/11/29/1-0.meta.json")
    with pytest.raises(RawStoreError, match="sidecar"):
        list(backend.store.list("ote", "d", *WIDE))


def test_put_stores_the_run_kind_and_list_returns_it(backend: Backend) -> None:
    backend.store.put("ote", "d", 1, 0, payload(), kind="backfill")
    [(_, got, kind)] = backend.store.list("ote", "d", *WIDE)
    assert (got, kind) == (payload(), "backfill")


def test_sidecar_written_before_kind_was_stored_reads_as_scheduled(
    backend: Backend,
) -> None:
    backend.store.put("ote", "d", 1, 0, payload(), kind="backfill")
    key = "ote/d/2026/11/29/1-0.meta.json"
    meta = json.loads(backend.read(key))
    del meta["kind"]
    backend.write(key, json.dumps(meta).encode())
    [(_, _, kind)] = backend.store.list("ote", "d", *WIDE)
    assert kind == "scheduled"


def _s3_store(backend: Backend) -> S3RawStore:
    if not isinstance(backend.store, S3RawStore):
        pytest.skip("S3 only; the filesystem equivalent is below")
    return backend.store


def test_s3_definite_content_failure_leaves_an_orphan_sidecar_list_ignores(
    backend: Backend, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _s3_store(backend)
    real = store._s3.put_object
    calls: list[int] = []

    def flaky(**kw: Any) -> Any:
        calls.append(1)
        if len(calls) == 2:
            raise OSError("boom")
        return real(**kw)

    monkeypatch.setattr(store._s3, "put_object", flaky)
    with pytest.raises(OSError):
        store.put("ote", "d", 1, 0, payload(), kind="scheduled")
    assert backend.keys() == ["ote/d/2026/11/29/1-0.meta.json"]
    assert list(store.list("ote", "d", *WIDE)) == []


def test_s3_ambiguous_content_failure_keeps_sidecar_and_list_works(
    backend: Backend, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The server commits the object, then the client sees a timeout.
    store = _s3_store(backend)
    real = store._s3.put_object
    calls: list[int] = []

    def commits_then_times_out(**kw: Any) -> Any:
        calls.append(1)
        out = real(**kw)
        if len(calls) == 2:
            raise ReadTimeoutError(endpoint_url="http://x")
        return out

    monkeypatch.setattr(store._s3, "put_object", commits_then_times_out)
    with pytest.raises(RawStoreError):
        store.put("ote", "d", 1, 0, payload(), kind="scheduled")
    assert backend.keys() == [
        "ote/d/2026/11/29/1-0.meta.json",
        "ote/d/2026/11/29/1-0.raw",
    ]
    assert [p for _, p, _ in store.list("ote", "d", *WIDE)] == [payload()]


def test_s3_errors_carry_no_credentials_or_urls() -> None:
    client = boto3.client(
        "s3",
        region_name="us-east-1",
        endpoint_url="http://127.0.0.1:1",  # nothing listens here
        aws_access_key_id="AKIDSECRET",
        aws_secret_access_key="SECRETKEY",
        config=Config(retries={"max_attempts": 1}),
    )
    store = S3RawStore("b", client)
    with pytest.raises(RawStoreError) as err:
        store.put("ote", "d", 1, 0, payload(), kind="scheduled")
    text = str(err.value)
    assert "AKIDSECRET" not in text and "SECRETKEY" not in text
    assert "127.0.0.1" not in text


class _FakeS3:
    """Endpoint that does not know conditional put: head_object, then plain put."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def put_object(self, **kw: Any) -> None:
        if "IfNoneMatch" in kw:
            raise ClientError({"Error": {"Code": "NotImplemented"}}, "PutObject")
        self.objects[kw["Key"]] = kw["Body"]

    def head_object(self, **kw: Any) -> None:
        if kw["Key"] not in self.objects:
            raise ClientError({"Error": {"Code": "404"}}, "HeadObject")


def test_endpoint_without_conditional_put_falls_back_to_head_then_put() -> None:
    fake = _FakeS3()
    store = S3RawStore("b", fake)  # type: ignore[arg-type]
    store.put("ote", "d", 1, 0, payload(), kind="scheduled")
    assert sorted(fake.objects) == [
        "ote/d/2026/11/29/1-0.meta.json",
        "ote/d/2026/11/29/1-0.raw",
    ]
    with pytest.raises(RawStoreError, match="already stored"):
        store.put("ote", "d", 1, 0, payload(content=b"x"), kind="scheduled")
    assert fake.objects["ote/d/2026/11/29/1-0.raw"] == b"<a/>"


def test_from_env_without_bucket_is_a_local_folder(tmp_path: Path) -> None:
    store = from_env({"INGEST_RAW_DIR": str(tmp_path / "raw")})
    assert isinstance(store, FsRawStore)
    store.put("ote", "d", 1, 0, payload(), kind="scheduled")
    assert (tmp_path / "raw/ote/d/2026/11/29/1-0.raw").exists()
    assert isinstance(from_env({}), FsRawStore)


def test_from_env_with_bucket_is_s3_and_needs_no_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AWS_ENDPOINT_URL_S3", raising=False)
    monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    store = from_env({"INGEST_RAW_S3_BUCKET": "b", "INGEST_RAW_DIR": "ignored"})
    assert isinstance(store, S3RawStore)
    assert store._bucket == "b"
    assert store._s3.meta.endpoint_url.endswith("amazonaws.com")


def test_fs_failed_raw_link_removes_our_sidecar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = FsRawStore(tmp_path)
    store.put("ote", "d", 1, 0, payload(content=b"old"), kind="scheduled")
    folder = tmp_path / "ote/d/2026/11/29"
    (folder / "1-0.meta.json").unlink()  # e.g. a partial restore
    with pytest.raises(RawStoreError):
        store.put("ote", "d", 1, 0, payload(content=b"new"), kind="scheduled")
    assert sorted(f.name for f in folder.iterdir()) == ["1-0.raw"]
    # same failure via an injected error on the second link only
    real_link = os.link
    calls: list[int] = []

    def flaky(src: str, dst: str) -> None:
        calls.append(1)
        if len(calls) == 2:
            raise OSError("disk")
        real_link(src, dst)

    monkeypatch.setattr("os.link", flaky)
    with pytest.raises(OSError):
        store.put("ote", "d", 2, 0, payload(), kind="scheduled")
    assert sorted(f.name for f in folder.iterdir()) == ["1-0.raw"]


def test_fs_failed_put_leaves_no_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = FsRawStore(tmp_path)
    store.put("ote", "d", 1, 0, payload(), kind="scheduled")
    with pytest.raises(RawStoreError):
        store.put("ote", "d", 1, 0, payload(), kind="scheduled")

    def boom(*_: object) -> None:
        raise OSError("disk")

    monkeypatch.setattr("os.link", boom)
    with pytest.raises(OSError):
        store.put("ote", "d", 2, 0, payload(), kind="scheduled")
    names = sorted(f.name for f in (tmp_path / "ote/d/2026/11/29").iterdir())
    assert names == ["1-0.meta.json", "1-0.raw"]
