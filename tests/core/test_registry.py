import sys
from pathlib import Path

import pytest

import sources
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
    (d / "source.yaml").write_text(
        manifest.replace("id: demo", f"id: {name}").replace(
            "INGEST_SECRET_DEMO_", f"INGEST_SECRET_{name.upper()}_"
        )
    )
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
    (b / "demo" / "scraper.py").write_text(
        SCRAPER.replace("Prices", "Other") % "prices"
    )
    da = discover(a)["demo"].datasets["prices"]
    db = discover(b)["demo"].datasets["prices"]
    assert type(da).__name__ == "Prices"
    assert type(db).__name__ == "Other"
    assert type(da).__module__ != type(db).__module__


def test_import_error_is_wrapped_and_module_dropped(tmp_path: Path) -> None:
    make(tmp_path, "demo")
    (tmp_path / "demo" / "scraper.py").write_text('raise RuntimeError("boom")\n')
    before = set(sys.modules)
    with pytest.raises(RegistryError, match=r"demo.*failed to import.*boom"):
        discover(tmp_path)
    assert set(sys.modules) == before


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


def test_default_root_is_repo_sources(monkeypatch: pytest.MonkeyPatch) -> None:
    repo_sources = Path(sources.__file__ or "").parent
    monkeypatch.chdir(repo_sources.parent)
    expected = {
        p.name
        for p in repo_sources.iterdir()
        if p.is_dir() and not p.name.startswith(("_", "."))
    }
    assert set(discover()) == expected


def test_repo_path_import_error_is_wrapped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Point the "repository sources package" at a temporary folder.
    monkeypatch.setattr(sources, "__path__", [str(tmp_path)])
    monkeypatch.setattr(sources, "__file__", str(tmp_path / "__init__.py"))
    make(tmp_path, "zz_tmp")
    (tmp_path / "zz_tmp" / "scraper.py").write_text('raise RuntimeError("boom")\n')
    before = set(sys.modules)
    try:
        with pytest.raises(RegistryError, match=r"zz_tmp.*failed to import.*boom"):
            discover(tmp_path)
        assert "sources.zz_tmp.scraper" not in sys.modules
    finally:
        for m in set(sys.modules) - before:
            del sys.modules[m]
