import json
from datetime import date
from pathlib import Path

import httpx
import pytest

from ingest.cli import main
from ingest.devtools.fixtures import AuthoringError, fixture_names, golden_path
from ingest.devtools.golden import golden
from ingest.devtools.record import record
from ingest.devtools.scaffold import new_source
from ingest.registry import LoadedSource, discover
from ingest.sdk import SourceClient
from tests.contract import checks
from tests.core.test_cli import SOURCE_YAML

SCRAPER = """\
from datetime import UTC, datetime

from ingest.sdk import Observation, RawPayload

CONTENTS = {contents}


class Prices:
    def fetch(self, window, client):
        for c in CONTENTS:
            yield RawPayload(
                content=c, media_type="text/plain", url="https://example.com/p",
                status=200, fetched_at=datetime(2026, 1, 1, 12, tzinfo=UTC),
            )

    def parse(self, raw):
        return [Observation(
            area="CZ", variable="price",
            delivery_start=datetime(2026, 1, 2, tzinfo=UTC), value=float(raw.content),
        )]


DATASETS = {{"prices": Prices()}}
"""


def demo(tmp_path: Path, contents: list[bytes]) -> LoadedSource:
    d = tmp_path / "demo"
    d.mkdir()
    (d / "source.yaml").write_text(SOURCE_YAML)
    (d / "scraper.py").write_text(SCRAPER.format(contents=contents))
    return discover(tmp_path)["demo"]


def client(src: LoadedSource) -> SourceClient:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise AssertionError("record must not call the network here")

    return SourceClient(src.manifest.http, transport=httpx.MockTransport(refuse))


def test_new_source_creates_a_loadable_source(tmp_path: Path) -> None:
    new_source(tmp_path, "foo")
    src = discover(tmp_path)["foo"]
    assert (src.path / "fixtures" / ".gitkeep").exists()
    assert (src.path / "expected" / ".gitkeep").exists()
    assert list(src.datasets) == list(src.manifest.datasets)


def test_new_source_refuses_existing_and_invalid_ids(tmp_path: Path) -> None:
    new_source(tmp_path, "foo")
    with pytest.raises(AuthoringError, match="already exists"):
        new_source(tmp_path, "foo")
    for bad in ("Foo", "1foo", "a-b", "../x", ""):
        with pytest.raises(AuthoringError, match="must match"):
            new_source(tmp_path, bad)


def test_scaffolded_source_fails_the_contract(tmp_path: Path) -> None:
    new_source(tmp_path, "foo")
    src = discover(tmp_path)["foo"]
    ds = next(iter(src.datasets))
    with pytest.raises(AssertionError, match=r"ingest record foo \w+ --date"):
        checks.dataset_has_fixture(src, ds)
    with pytest.raises(AssertionError, match="CHANGE-ME"):
        checks.manifest_has_no_placeholders(src, ds)


def test_record_writes_numbered_fixtures_and_refuses_to_overwrite(
    tmp_path: Path,
) -> None:
    src = demo(tmp_path, [b"1.5", b"2.5"])
    written = record(src, "prices", date(2026, 1, 2), "normal", client(src))
    assert written == ["normal", "normal-2"]
    assert fixture_names(src.path, "prices") == ["normal", "normal-2"]
    with pytest.raises(AuthoringError, match="already exists"):
        record(src, "prices", date(2026, 1, 2), "normal", client(src))


def test_record_refuses_oversize_payload_and_writes_nothing(tmp_path: Path) -> None:
    src = demo(tmp_path, [b"1.5", b"9" * 65537])
    with pytest.raises(AuthoringError, match="narrower"):
        record(src, "prices", date(2026, 1, 2), "big", client(src))
    assert fixture_names(src.path, "prices") == []


def test_golden_round_trips_through_the_contract(tmp_path: Path) -> None:
    src = demo(tmp_path, [b"1.5"])
    record(src, "prices", date(2026, 1, 2), "normal", client(src))
    summary = golden(src, "prices", None)
    assert "normal: 1 observations" in summary
    assert "CZ/price" in summary
    text = golden_path(src.path, "prices", "normal").read_text()
    assert text.endswith("\n") and json.loads(text)[0]["value"] == 1.5
    assert json.loads(text)[0]["delivery_start"] == "2026-01-02T00:00:00Z"
    checks.parse_matches_golden(src, "prices")
    checks.every_golden_has_a_fixture_and_vice_versa(src, "prices")
    checks.parse_is_deterministic(src, "prices")


def test_golden_refuses_output_that_fails_validation(tmp_path: Path) -> None:
    src = demo(tmp_path, [b"99"])  # manifest allows 0..10
    record(src, "prices", date(2026, 1, 2), "bad", client(src))
    with pytest.raises(AuthoringError, match="outside"):
        golden(src, "prices", None)
    assert not golden_path(src.path, "prices", "bad").exists()


def test_cli_commands(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = str(tmp_path)
    assert main(["--sources", root, "new-source", "foo"]) == 0
    assert "ingest record foo" in capsys.readouterr().out
    assert main(["--sources", root, "new-source", "foo"]) == 2
    assert "already exists" in capsys.readouterr().err
    src = demo(tmp_path, [b"1.5"])
    when = ["--date", "2026-01-02", "--name", "normal"]
    assert main(["--sources", root, "record", "demo", "prices", *when]) == 0
    assert "ingest golden demo prices" in capsys.readouterr().out
    assert main(["--sources", root, "golden", "demo", "prices"]) == 0
    assert golden_path(src.path, "prices", "normal").exists()
    assert main(["--sources", root, "record", "demo", "prices", *when]) == 2
