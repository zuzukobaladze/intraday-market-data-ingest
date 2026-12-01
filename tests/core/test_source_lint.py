from pathlib import Path

import pytest

from ingest.cli import main
from ingest.devtools.source_lint import lint_sources


def make(tmp_path: Path, files: dict[str, str]) -> list[str]:
    for rel, text in {"__init__.py": "", **files}.items():
        path = tmp_path / "demo" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return lint_sources(tmp_path)


@pytest.mark.parametrize(
    "code",
    [
        "import pytest",
        "import sys",
        "import os.path",
        "from tests.contract import checks",
        "import ingest.sdk.http",
        "from ingest.sdk.http import SourceClient",
        "from ingest import db",
        "from .. import other",
        "import httpx",
    ],
)
def test_forbidden_imports(tmp_path: Path, code: str) -> None:
    (v,) = make(tmp_path, {"scraper.py": code + "\n"})
    assert v.startswith(f"{tmp_path / 'demo' / 'scraper.py'}:1:")
    assert "allowlist" in v or "ingest.sdk" in v or "inside" in v


@pytest.mark.parametrize(
    "code",
    [
        "import csv, json",
        "from collections.abc import Iterable",
        "from datetime import date",
        "from zoneinfo import ZoneInfo",
        "from ingest.sdk import Observation",
        "import ingest.sdk",
        "import defusedxml.ElementTree as ET",
        "from defusedxml import ElementTree",
        "from __future__ import annotations",
        "from . import helpers",
        "from .helpers import parse_line",
    ],
)
def test_allowed_imports(tmp_path: Path, code: str) -> None:
    assert make(tmp_path, {"scraper.py": code + "\n"}) == []


def test_allowlist_message_names_the_shared_file(tmp_path: Path) -> None:
    (v,) = make(tmp_path, {"scraper.py": "import sys\n"})
    assert "source_lint.py" in v and "shared-code" in v


@pytest.mark.parametrize(
    "code",
    [
        '__import__("sys")',
        'eval("1")',
        'exec("x=1")',
        'compile("1", "f", "eval")',
        'open("x")',
        "globals()",
        "vars()",
        "breakpoint()",
        "__builtins__.open",
    ],
)
def test_dangerous_builtins(tmp_path: Path, code: str) -> None:
    (v,) = make(tmp_path, {"scraper.py": code + "\n"})
    assert ":1:" in v


def test_init_must_be_empty_or_docstring(tmp_path: Path) -> None:
    assert make(tmp_path, {"__init__.py": '"""Docs."""\n'}) == []
    (v,) = make(tmp_path, {"__init__.py": "X = 1\n"})
    assert "__init__.py" in v and "statements" in v


@pytest.mark.parametrize(
    "rel", ["conftest.py", "pytest.ini", "tests/test_x.py", "notes.md", "fixtures/a.py"]
)
def test_forbidden_files(tmp_path: Path, rel: str) -> None:
    (v,) = make(tmp_path, {rel: ""})
    assert rel in v and "not allowed" in v


def test_allowed_files(tmp_path: Path) -> None:
    files = {
        "scraper.py": "",
        "helpers.py": "",
        "source.yaml": "",
        "fixtures/p/a.raw": "",
        "fixtures/p/a.meta.json": "{}",
        "expected/p/a.json": "[]",
        "fixtures/.gitkeep": "",
    }
    assert make(tmp_path, files) == []


def test_syntax_error_is_a_violation(tmp_path: Path) -> None:
    (v,) = make(tmp_path, {"scraper.py": "def (:\n"})
    assert "syntax" in v


def test_example_source_passes() -> None:
    assert lint_sources(Path("sources")) == []


def test_cli_exit_codes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    make(tmp_path, {"scraper.py": "import sys\n"})
    assert main(["--sources", str(tmp_path), "lint-sources"]) == 1
    assert "scraper.py:1:" in capsys.readouterr().out
    (tmp_path / "demo" / "scraper.py").write_text("")
    assert main(["--sources", str(tmp_path), "lint-sources"]) == 0
