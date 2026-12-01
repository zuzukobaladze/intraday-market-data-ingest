"""Finds source folders and imports their scrapers."""

import hashlib
import importlib
import importlib.util
import sys
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

import sources
from ingest.manifest import Manifest, load_manifest
from ingest.sdk import Dataset

# The installed `sources` package, so commands work from any directory.
DEFAULT_ROOT = Path(sources.__file__ or "").parent


class RegistryError(Exception):
    """A source folder is incomplete or its scraper disagrees with its manifest."""


@dataclass(frozen=True)
class LoadedSource:
    manifest: Manifest
    datasets: dict[str, Dataset]
    path: Path


def _import_scraper(root: Path, source_id: str) -> ModuleType:
    # The repository's own sources are imported normally as `sources.<id>.scraper`.
    # Any other root is loaded from file under `_sources_<hash of root>.<id>.scraper`,
    # so same-named sources in different roots never share a module.
    folder = root / source_id
    if root.resolve() == Path(sources.__file__ or "").parent.resolve():
        try:
            return importlib.import_module(f"sources.{source_id}.scraper")
        except Exception as e:
            raise RegistryError(f"{folder}: scraper.py failed to import: {e}") from e
    tag = hashlib.sha1(str(root.resolve()).encode()).hexdigest()[:8]
    name = f"_sources_{tag}.{source_id}.scraper"
    spec = importlib.util.spec_from_file_location(name, folder / "scraper.py")
    if spec is None or spec.loader is None:
        raise RegistryError(f"{folder}: cannot load scraper.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except Exception as e:
        sys.modules.pop(name, None)
        raise RegistryError(f"{folder}: scraper.py failed to import: {e}") from e
    return module


def source_ids(root: Path = DEFAULT_ROOT) -> list[str]:
    """Names of the source folders under `root`, without loading any of them."""
    if not root.is_dir():
        raise RegistryError(f"sources directory {root} not found")
    return sorted(
        p.name for p in root.iterdir() if p.is_dir() and p.name[0] not in "_."
    )


def load_source(root: Path, source_id: str) -> LoadedSource:
    """Load one source folder, so a broken neighbour cannot stop it."""
    folder = root / source_id
    manifest_path = folder / "source.yaml"
    if not manifest_path.is_file():
        raise RegistryError(f"{folder}: missing source.yaml")
    manifest = load_manifest(manifest_path)
    module = _import_scraper(root, source_id)
    declared: Any = getattr(module, "DATASETS", None)
    if not isinstance(declared, dict):
        raise RegistryError(f"{folder}: scraper.py must define a DATASETS dict")
    if set(declared) != set(manifest.datasets):
        raise RegistryError(
            f"{folder}: DATASETS keys {sorted(declared)} differ from "
            f"manifest datasets {sorted(manifest.datasets)}"
        )
    return LoadedSource(manifest, declared, folder)


def discover(root: Path = DEFAULT_ROOT) -> dict[str, LoadedSource]:
    """Load every source folder under `root`, whether or not it is enabled."""
    return {i: load_source(root, i) for i in source_ids(root)}
