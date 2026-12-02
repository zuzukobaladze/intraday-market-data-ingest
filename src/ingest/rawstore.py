"""Write-once store for provider responses, kept so they can be parsed again later."""

import hashlib
import json
import os
import re
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol

import boto3
from botocore.client import Config
from botocore.exceptions import BotoCoreError, ClientError

from ingest.sdk import RawPayload

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

_IDENT = re.compile(r"[a-z][a-z0-9_]*")
Kind = Literal["scheduled", "backfill"]


class RawStoreError(Exception):
    """Stored data is missing or does not match its recorded checksum."""


class KeyExistsError(RawStoreError):
    """The key is already stored; payloads are write-once, so use a new seq."""


class RawStore(Protocol):
    def put(
        self,
        source: str,
        dataset: str,
        run_id: int,
        seq: int,
        payload: RawPayload,
        *,
        kind: Kind,
    ) -> str:
        """Store a payload and the kind of run that fetched it; return its reference."""
        ...

    def list(
        self, source: str, dataset: str, fetched_from: datetime, fetched_to: datetime
    ) -> Iterator[tuple[str, RawPayload, Kind]]:
        """(reference, payload, run kind) with fetched_from <= fetched_at < fetched_to,
        oldest first."""
        ...


def _ident(name: str, value: str) -> None:
    if not _IDENT.fullmatch(value):
        raise ValueError(f"{name} must match [a-z][a-z0-9_]*: {value!r}")


def encode_sidecar(payload: RawPayload) -> bytes:
    """The metadata file stored next to a payload's bytes (also used by fixtures)."""
    sidecar = payload.model_dump(mode="json", exclude={"content"})
    sidecar["sha256"] = hashlib.sha256(payload.content).hexdigest()
    return json.dumps(sidecar, sort_keys=True).encode()


def decode_payload(content: bytes, sidecar: bytes, where: str) -> RawPayload:
    """Rebuild a payload from its bytes and sidecar, checking the checksum."""
    meta = json.loads(sidecar)
    if hashlib.sha256(content).hexdigest() != meta.pop("sha256"):
        raise RawStoreError(f"{where}: content does not match stored sha256")
    return RawPayload(content=content, **meta)


def _base(source: str, dataset: str, run_id: int, seq: int, payload: RawPayload) -> str:
    """Validate the identifiers and return the key without its extension."""
    _ident("source", source)
    _ident("dataset", dataset)
    for n in (run_id, seq):
        if not isinstance(n, int) or isinstance(n, bool) or n < 0:
            raise ValueError(f"run_id and seq must be non-negative ints: {n!r}")
    return f"{source}/{dataset}/{payload.fetched_at:%Y/%m/%d}/{run_id}-{seq}"


def _sidecar_with_kind(payload: RawPayload, kind: Kind) -> bytes:
    # The run kind lives with the payload, so a reparse needs no database.
    return json.dumps(
        {**json.loads(encode_sidecar(payload)), "kind": kind}, sort_keys=True
    ).encode()


def _kind_of(sidecar: bytes) -> Kind:
    # Sidecars written before the kind was stored came from scheduled runs.
    return "backfill" if json.loads(sidecar).get("kind") == "backfill" else "scheduled"


def _check_range(
    source: str, dataset: str, fetched_from: datetime, fetched_to: datetime
) -> None:
    _ident("source", source)
    _ident("dataset", dataset)
    if fetched_from.tzinfo is None or fetched_to.tzinfo is None:
        raise ValueError("fetched_from and fetched_to must be timezone-aware")


def _days(fetched_from: datetime, fetched_to: datetime) -> Sequence[date]:
    if not fetched_from < fetched_to:
        return ()
    day = fetched_from.astimezone(UTC).date()
    last = (fetched_to - timedelta.resolution).astimezone(UTC).date()
    return [day + timedelta(days=n) for n in range((last - day).days + 1)]


class FsRawStore:
    def __init__(self, root: Path) -> None:
        self._root = root

    def put(
        self,
        source: str,
        dataset: str,
        run_id: int,
        seq: int,
        payload: RawPayload,
        *,
        kind: Kind,
    ) -> str:
        base = _base(source, dataset, run_id, seq, payload)
        ref = f"{base}.raw"
        raw, meta = self._root / ref, self._root / f"{base}.meta.json"
        raw.parent.mkdir(parents=True, exist_ok=True)
        # Deliberate: a crash between the two links leaves an orphan sidecar. list()
        # ignores it, and a retry of that exact key raises KeyExistsError (the safe
        # side: the alternative could overwrite data); use a new seq. Needs a
        # filesystem with hard links.
        tmps: list[str] = []
        meta_linked = False
        try:
            # Same directory as the targets, so os.link below stays on one filesystem.
            for data in (_sidecar_with_kind(payload, kind), payload.content):
                fd, name = tempfile.mkstemp(dir=raw.parent, suffix=".tmp")
                tmps.append(name)
                with os.fdopen(fd, "wb") as f:
                    f.write(data)
            # link() never overwrites; sidecar first so a .raw always has its metadata.
            os.link(tmps[0], meta)
            meta_linked = True
            os.link(tmps[1], raw)
        except FileExistsError:
            if meta_linked:
                meta.unlink(missing_ok=True)
            raise KeyExistsError(f"{ref}: already stored") from None
        except BaseException:
            if meta_linked:
                meta.unlink(missing_ok=True)
            raise
        finally:
            for name in tmps:
                Path(name).unlink(missing_ok=True)
        return ref

    def list(
        self, source: str, dataset: str, fetched_from: datetime, fetched_to: datetime
    ) -> Iterator[tuple[str, RawPayload, Kind]]:
        # Validate now, not on first iteration; the generator does the reading.
        _check_range(source, dataset, fetched_from, fetched_to)
        return self._scan(source, dataset, fetched_from, fetched_to)

    def _scan(
        self, source: str, dataset: str, fetched_from: datetime, fetched_to: datetime
    ) -> Iterator[tuple[str, RawPayload, Kind]]:
        found: Sequence[tuple[datetime, str, RawPayload, Kind]] = ()
        for day in _days(fetched_from, fetched_to):
            found = (*found, *self._read_day(source, dataset, day))
        for at, ref, payload, kind in sorted(found, key=lambda t: (t[0], t[1])):
            if fetched_from <= at < fetched_to:
                yield ref, payload, kind

    def _read_day(
        self, source: str, dataset: str, day: date
    ) -> Sequence[tuple[datetime, str, RawPayload, Kind]]:
        folder = self._root / source / dataset / f"{day:%Y/%m/%d}"
        out: dict[str, tuple[datetime, str, RawPayload, Kind]] = {}
        for raw in sorted(folder.glob("*.raw")):
            ref = raw.relative_to(self._root).as_posix()
            meta_path = raw.with_name(raw.stem + ".meta.json")
            if not meta_path.exists():
                raise RawStoreError(f"{ref}: sidecar missing")
            sidecar = meta_path.read_bytes()
            payload = decode_payload(raw.read_bytes(), sidecar, ref)
            out[ref] = (payload.fetched_at, ref, payload, _kind_of(sidecar))
        return tuple(out.values())


class S3RawStore:
    """Same layout as FsRawStore, in an S3-compatible bucket (path-style addressing).

    `prefix` namespaces keys inside the bucket; references stay prefix-free.
    """

    def __init__(
        self, bucket: str, client: "S3Client | None" = None, *, prefix: str = ""
    ) -> None:
        self._bucket, self._prefix = bucket, prefix
        self._s3 = client or boto3.client(
            "s3", config=Config(s3={"addressing_style": "path"})
        )

    def put(
        self,
        source: str,
        dataset: str,
        run_id: int,
        seq: int,
        payload: RawPayload,
        *,
        kind: Kind,
    ) -> str:
        base = _base(source, dataset, run_id, seq, payload)
        meta = f"{base}.meta.json"
        # Sidecar first so a .raw always has its metadata. A crash between the two
        # leaves an orphan sidecar that list() ignores; a retry of that key fails.
        self._create(meta, _sidecar_with_kind(payload, kind))
        # Never delete the sidecar if this fails: an S3 error does not prove the object
        # was not stored (timeout after commit), and a .raw without a sidecar breaks
        # list(). An orphan sidecar is harmless; list() ignores it.
        self._create(f"{base}.raw", payload.content)
        return f"{base}.raw"

    def _create(self, ref: str, data: bytes) -> None:
        key = self._prefix + ref
        try:
            self._call("put", Key=key, Body=data, IfNoneMatch="*", error_key=ref)
        except _NotImplemented:
            # shortcut: an endpoint without conditional put gets head-then-put, which
            # has a race between the two calls; bucket versioning keeps the overwritten
            # bytes. Upgrade by using an endpoint that supports IfNoneMatch.
            if self._exists(key):
                raise KeyExistsError(f"{ref}: already stored") from None
            self._call("put", Key=key, Body=data, error_key=ref)

    def _exists(self, key: str) -> bool:
        try:
            self._s3.head_object(Bucket=self._bucket, Key=key)
        except ClientError as err:
            if err.response["Error"]["Code"] in ("404", "NoSuchKey", "NotFound"):
                return False
            raise RawStoreError(_describe("head", key, err)) from None
        except BotoCoreError as err:
            raise RawStoreError(_describe("head", key, err)) from None
        return True

    def _call(self, op: str, *, error_key: str = "", **kw: Any) -> Any:
        """Run one S3 call; failures become RawStoreError without credentials."""
        key = kw["Key"]
        fn = getattr(self._s3, f"{op}_object")
        try:
            return fn(Bucket=self._bucket, **kw)
        except ClientError as err:
            code = err.response["Error"]["Code"]
            if code in ("PreconditionFailed", "412"):
                raise KeyExistsError(f"{error_key or key}: already stored") from None
            if code == "NotImplemented":
                raise _NotImplemented from None
            if code in ("NoSuchKey", "404"):
                raise _Missing from None
            raise RawStoreError(_describe(op, key, err)) from None
        except BotoCoreError as err:
            raise RawStoreError(_describe(op, key, err)) from None

    def list(
        self, source: str, dataset: str, fetched_from: datetime, fetched_to: datetime
    ) -> Iterator[tuple[str, RawPayload, Kind]]:
        _check_range(source, dataset, fetched_from, fetched_to)
        return self._scan(source, dataset, fetched_from, fetched_to)

    def _scan(
        self, source: str, dataset: str, fetched_from: datetime, fetched_to: datetime
    ) -> Iterator[tuple[str, RawPayload, Kind]]:
        found: list[tuple[datetime, str, RawPayload, Kind]] = []
        for day in _days(fetched_from, fetched_to):
            for ref in self._refs(f"{source}/{dataset}/{day:%Y/%m/%d}/"):
                payload, kind = self._read(ref)
                found.append((payload.fetched_at, ref, payload, kind))
        for at, ref, payload, kind in sorted(found, key=lambda t: (t[0], t[1])):
            if fetched_from <= at < fetched_to:
                yield ref, payload, kind

    def _refs(self, day_prefix: str) -> Iterator[str]:
        pages = self._s3.get_paginator("list_objects_v2")
        try:
            for page in pages.paginate(
                Bucket=self._bucket, Prefix=self._prefix + day_prefix
            ):
                for obj in page.get("Contents", []):
                    if obj["Key"].endswith(".raw"):
                        yield obj["Key"][len(self._prefix) :]
        except (ClientError, BotoCoreError) as err:
            raise RawStoreError(_describe("list", day_prefix, err)) from None

    def _read(self, ref: str) -> tuple[RawPayload, Kind]:
        try:
            sidecar = self._get(f"{ref[: -len('.raw')]}.meta.json")
        except _Missing:
            raise RawStoreError(f"{ref}: sidecar missing") from None
        try:
            content = self._get(ref)
        except _Missing:
            raise RawStoreError(f"{ref}: content missing") from None
        return decode_payload(content, sidecar, ref), _kind_of(sidecar)

    def _get(self, ref: str) -> bytes:
        body = self._call("get", Key=self._prefix + ref)["Body"]
        try:
            return bytes(body.read())
        except BotoCoreError as err:
            raise RawStoreError(_describe("get", ref, err)) from None


class _NotImplemented(Exception):
    """Endpoint does not support conditional put."""


class _Missing(Exception):
    """No such key."""


def _describe(op: str, key: str, err: Exception) -> str:
    # Never str(err): only the error code and class, so no signed URL can leak.
    code = err.response["Error"]["Code"] if isinstance(err, ClientError) else ""
    return f"S3 {op} {key}: {type(err).__name__} {code}".rstrip()


def from_env(environ: Mapping[str, str]) -> RawStore:
    """S3 when INGEST_RAW_S3_BUCKET is set (endpoint, region and credentials come from
    boto3's standard variables), otherwise a local folder."""
    if bucket := environ.get("INGEST_RAW_S3_BUCKET"):
        return S3RawStore(bucket)
    return FsRawStore(Path(environ.get("INGEST_RAW_DIR", "var/raw")))
