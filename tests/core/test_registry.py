from pathlib import Path

import pytest

from ingest.registry import RegistryError, discover
from tests.core.test_manifest import VALID

SCRAPER = """\
class Prices:
    def fetch(self, window, client):
        return []

    def parse(self, raw):
        return []


DATASETS = {"%s": Prices()}
"""


def make(root: Path, name: str, dataset: str = "prices", manifest: str = VALID) -> None:
    d = root / name
    d.mkdir()
    (d / "source.yaml").write_text(manifest.replace("id: demo", f"id: {name}"))
    (d / "scraper.py").write_text(SCRAPER % dataset)


def test_discover_loads_sources_and_skips_non_sources(tmp_path: Path) -> None:
    make(tmp_path, "demo")
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "_template").mkdir()
    found = discover(tmp_path)
    assert list(found) == ["demo"]
    assert list(found["demo"].datasets) == ["prices"]
    assert found["demo"].path == tmp_path / "demo"


def test_two_roots_do_not_share_modules(tmp_path: Path) -> None:
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    make(a, "demo")
    make(b, "demo")
    assert discover(a)["demo"].datasets is not discover(b)["demo"].datasets


def test_datasets_key_mismatch(tmp_path: Path) -> None:
    make(tmp_path, "demo", dataset="other")
    with pytest.raises(RegistryError, match="DATASETS"):
        discover(tmp_path)


def test_folder_without_manifest(tmp_path: Path) -> None:
    (tmp_path / "demo").mkdir()
    with pytest.raises(RegistryError, match=r"source\.yaml"):
        discover(tmp_path)


def test_missing_datasets_attribute(tmp_path: Path) -> None:
    make(tmp_path, "demo")
    (tmp_path / "demo" / "scraper.py").write_text("X = 1\n")
    with pytest.raises(RegistryError, match="DATASETS"):
        discover(tmp_path)


def test_default_root_is_repo_sources() -> None:
    assert discover() == {}
