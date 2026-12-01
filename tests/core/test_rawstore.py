import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ingest.rawstore import FsRawStore, RawStoreError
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


def test_put_then_list_round_trips_and_returns_reference(tmp_path: Path) -> None:
    store = FsRawStore(tmp_path)
    ref = store.put("ote", "ida_prices", 42, 0, payload(), kind="scheduled")
    assert ref == "ote/ida_prices/2026/11/29/42-0.raw"
    assert list(store.list("ote", "ida_prices", *WIDE)) == [
        (ref, payload(), "scheduled")
    ]


def test_binary_content_round_trips(tmp_path: Path) -> None:
    store = FsRawStore(tmp_path)
    data = bytes(range(256)) + b"\r\n\x00"
    store.put("ote", "d", 1, 0, payload(content=data), kind="scheduled")
    [(_, got, _)] = store.list("ote", "d", *WIDE)
    assert got.content == data


def test_put_existing_key_raises_and_keeps_original(tmp_path: Path) -> None:
    store = FsRawStore(tmp_path)
    store.put("ote", "d", 1, 0, payload(content=b"first"), kind="scheduled")
    with pytest.raises(FileExistsError):
        store.put("ote", "d", 1, 0, payload(content=b"second"), kind="scheduled")
    assert [p.content for _, p, _ in store.list("ote", "d", *WIDE)] == [b"first"]
    assert sorted(f.name for f in (tmp_path / "ote/d/2026/11/29").iterdir()) == [
        "1-0.meta.json",
        "1-0.raw",
    ]


def test_sidecar_has_fields_and_sha(tmp_path: Path) -> None:
    FsRawStore(tmp_path).put(
        "ote", "d", 1, 0, payload(content=b"abc"), kind="scheduled"
    )
    meta = json.loads((tmp_path / "ote/d/2026/11/29/1-0.meta.json").read_text())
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
def test_bad_identifiers_rejected_before_touching_disk(
    tmp_path: Path, bad: str
) -> None:
    store = FsRawStore(tmp_path / "root")
    with pytest.raises(ValueError):
        store.put(bad, "d", 1, 0, payload(), kind="scheduled")
    with pytest.raises(ValueError):
        store.put("s", bad, 1, 0, payload(), kind="scheduled")
    with pytest.raises(ValueError):
        store.list(bad, "d", *WIDE)
    assert not (tmp_path / "root").exists()


@pytest.mark.parametrize(
    "run_id,seq", [(-1, 0), (0, -1), (True, 0), (0, True), (1.5, 0), (0, 1.5)]
)
def test_bad_run_id_or_seq_rejected(tmp_path: Path, run_id: Any, seq: Any) -> None:
    with pytest.raises(ValueError):
        FsRawStore(tmp_path).put("s", "d", run_id, seq, payload(), kind="scheduled")
    assert not any(tmp_path.iterdir())


def test_failed_raw_link_removes_our_sidecar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = FsRawStore(tmp_path)
    store.put("ote", "d", 1, 0, payload(content=b"old"), kind="scheduled")
    folder = tmp_path / "ote/d/2026/11/29"
    (folder / "1-0.meta.json").unlink()  # e.g. a partial restore
    with pytest.raises(FileExistsError):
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


def test_failed_put_leaves_no_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = FsRawStore(tmp_path)
    store.put("ote", "d", 1, 0, payload(), kind="scheduled")
    with pytest.raises(FileExistsError):
        store.put("ote", "d", 1, 0, payload(), kind="scheduled")

    def boom(*_: object) -> None:
        raise OSError("disk")

    monkeypatch.setattr("os.link", boom)
    with pytest.raises(OSError):
        store.put("ote", "d", 2, 0, payload(), kind="scheduled")
    names = sorted(f.name for f in (tmp_path / "ote/d/2026/11/29").iterdir())
    assert names == ["1-0.meta.json", "1-0.raw"]


def test_list_is_half_open_and_ordered_by_fetch_time(tmp_path: Path) -> None:
    store = FsRawStore(tmp_path)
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


def test_list_empty_when_nothing_stored_or_range_empty(tmp_path: Path) -> None:
    store = FsRawStore(tmp_path)
    assert list(store.list("ote", "d", *WIDE)) == []
    store.put("ote", "d", 1, 0, payload(), kind="scheduled")
    assert list(store.list("ote", "d", T0, T0)) == []


def test_list_rejects_naive_bounds(tmp_path: Path) -> None:
    store = FsRawStore(tmp_path)
    with pytest.raises(ValueError):
        store.list("ote", "d", datetime(2026, 1, 1), T0)  # noqa: DTZ001
    with pytest.raises(ValueError):
        store.list("ote", "d", T0, datetime(2026, 1, 2))  # noqa: DTZ001


def test_list_detects_corrupted_content(tmp_path: Path) -> None:
    store = FsRawStore(tmp_path)
    store.put("ote", "d", 1, 0, payload(), kind="scheduled")
    (tmp_path / "ote/d/2026/11/29/1-0.raw").write_bytes(b"tampered")
    with pytest.raises(RawStoreError, match="sha256"):
        list(store.list("ote", "d", *WIDE))


def test_list_detects_missing_sidecar(tmp_path: Path) -> None:
    store = FsRawStore(tmp_path)
    store.put("ote", "d", 1, 0, payload(), kind="scheduled")
    (tmp_path / "ote/d/2026/11/29/1-0.meta.json").unlink()
    with pytest.raises(RawStoreError, match="sidecar"):
        list(store.list("ote", "d", *WIDE))


def test_put_stores_the_run_kind_and_list_returns_it(tmp_path: Path) -> None:
    store = FsRawStore(tmp_path)
    store.put("ote", "d", 1, 0, payload(), kind="backfill")
    [(_, got, kind)] = store.list("ote", "d", *WIDE)
    assert (got, kind) == (payload(), "backfill")


def test_sidecar_written_before_kind_was_stored_reads_as_scheduled(
    tmp_path: Path,
) -> None:
    store = FsRawStore(tmp_path)
    store.put("ote", "d", 1, 0, payload(), kind="backfill")
    path = tmp_path / "ote/d/2026/11/29/1-0.meta.json"
    meta = json.loads(path.read_text())
    del meta["kind"]
    path.write_text(json.dumps(meta))
    [(_, _, kind)] = store.list("ote", "d", *WIDE)
    assert kind == "scheduled"
