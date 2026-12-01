"""Write-once store for provider responses, kept so they can be parsed again later."""

import hashlib
import json
import os
import re
import tempfile
from collections.abc import Iterator, Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Literal, Protocol

from ingest.sdk import RawPayload

_IDENT = re.compile(r"[a-z][a-z0-9_]*")
Kind = Literal["scheduled", "backfill"]


class RawStoreError(Exception):
    """Stored data is missing or does not match its recorded checksum."""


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
        _ident("source", source)
        _ident("dataset", dataset)
        for n in (run_id, seq):
            if not isinstance(n, int) or isinstance(n, bool) or n < 0:
                raise ValueError(f"run_id and seq must be non-negative ints: {n!r}")
        day = f"{source}/{dataset}/{payload.fetched_at:%Y/%m/%d}"
        ref = f"{day}/{run_id}-{seq}.raw"
        raw, meta = self._root / ref, self._root / f"{day}/{run_id}-{seq}.meta.json"
        raw.parent.mkdir(parents=True, exist_ok=True)
        # Deliberate: a crash between the two links leaves an orphan sidecar. list()
        # ignores it, and a retry of that exact key raises FileExistsError (the safe
        # side: the alternative could overwrite data); use a new seq. Needs a
        # filesystem with hard links.
        tmps: list[str] = []
        meta_linked = False
        try:
            # Same directory as the targets, so os.link below stays on one filesystem.
            # The run kind lives with the payload, so a reparse needs no database.
            sidecar = {**json.loads(encode_sidecar(payload)), "kind": kind}
            encoded = json.dumps(sidecar, sort_keys=True).encode()
            for data in (encoded, payload.content):
                fd, name = tempfile.mkstemp(dir=raw.parent, suffix=".tmp")
                tmps.append(name)
                with os.fdopen(fd, "wb") as f:
                    f.write(data)
            # link() never overwrites; sidecar first so a .raw always has its metadata.
            os.link(tmps[0], meta)
            meta_linked = True
            os.link(tmps[1], raw)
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
        _ident("source", source)
        _ident("dataset", dataset)
        if fetched_from.tzinfo is None or fetched_to.tzinfo is None:
            raise ValueError("fetched_from and fetched_to must be timezone-aware")
        return self._scan(source, dataset, fetched_from, fetched_to)

    def _scan(
        self, source: str, dataset: str, fetched_from: datetime, fetched_to: datetime
    ) -> Iterator[tuple[str, RawPayload, Kind]]:
        found: Sequence[tuple[datetime, str, RawPayload, Kind]] = ()
        if fetched_from < fetched_to:
            day = fetched_from.astimezone(UTC).date()
            last = (fetched_to - timedelta.resolution).astimezone(UTC).date()
            for n in range((last - day).days + 1):
                found = (
                    *found,
                    *self._read_day(source, dataset, day + timedelta(days=n)),
                )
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
            # Sidecars written before the kind was stored came from scheduled runs.
            stored = json.loads(sidecar).get("kind")
            kind: Kind = "backfill" if stored == "backfill" else "scheduled"
            out[ref] = (payload.fetched_at, ref, payload, kind)
        return tuple(out.values())
