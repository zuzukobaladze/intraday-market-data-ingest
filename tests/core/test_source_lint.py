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


@pytest.mark.parametrize(
    "comment",
    [
        "# noqa",
        "# noqa: TID251, DTZ011",
        "# NOQA:E501",
        "# ruff: noqa",
        "# ruff: noqa: DTZ",
        "# flake8: noqa",
        "# type: ignore",
        "# type: ignore[attr-defined]",
        "# mypy: ignore-errors",
    ],
)
def test_suppression_comments_are_rejected(tmp_path: Path, comment: str) -> None:
    (v,) = make(tmp_path, {"scraper.py": f"X = 1\nY = 2  {comment}\n"})
    assert v.startswith(f"{tmp_path / 'demo' / 'scraper.py'}:2:")
    assert "suppression" in v and "not allowed in a source" in v


def test_clock_hidden_behind_noqa_is_rejected(tmp_path: Path) -> None:
    code = (
        "from datetime import UTC, date, datetime\n"
        "A = date.today()  # noqa: TID251, DTZ011\n"
        "B = datetime.now(UTC).year  # noqa: TID251\n"
    )
    assert [v.split(":")[-3] for v in make(tmp_path, {"scraper.py": code})] == [
        "2",
        "3",
    ]


def test_suppression_words_inside_strings_are_fine(tmp_path: Path) -> None:
    code = 'X = "# noqa"\nY = """type: ignore"""\n# a normal comment\n'
    assert make(tmp_path, {"scraper.py": code}) == []


@pytest.mark.parametrize(
    "code",
    [
        "from xml.sax.saxutils import escape",
        "from xml.sax.saxutils import escape, quoteattr",
    ],
)
def test_saxutils_escape_and_quoteattr_are_allowed(tmp_path: Path, code: str) -> None:
    assert make(tmp_path, {"scraper.py": code + "\n"}) == []


@pytest.mark.parametrize(
    "code",
    [
        "import xml.sax.saxutils",
        "from xml.sax import saxutils",
        "from xml.sax.saxutils import XMLGenerator",
        "from xml.sax.saxutils import escape, XMLGenerator",
        "from xml.sax.saxutils import *",
        "import xml.sax",
        "from xml.sax import make_parser",
        "import xml.etree",
    ],
)
def test_other_xml_forms_are_not(tmp_path: Path, code: str) -> None:
    (v,) = make(tmp_path, {"scraper.py": code + "\n"})
    assert "allowlist" in v


def test_symlinks_are_rejected(
    tmp_path: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    make(tmp_path, {"scraper.py": ""})
    target = tmp_path_factory.mktemp("elsewhere")
    (target / "x.raw").write_text("")
    (tmp_path / "demo" / "helpers.py").symlink_to(target / "x.raw")
    (tmp_path / "demo" / "fixtures").mkdir()
    (tmp_path / "demo" / "fixtures" / "p").symlink_to(target)
    (tmp_path / "linked").symlink_to(tmp_path / "demo")
    out = lint_sources(tmp_path)
    assert len([v for v in out if "symlink" in v]) == 3, out


PERIOD_MANIFEST = (
    "id: demo\ndatasets:\n"
    "  a: {{period_indexed: {a}}}\n"
    "  b: {{period_indexed: false}}\n"
)


@pytest.mark.parametrize(
    "code",
    [
        "from ingest.sdk import period_start_utc\n",
        "import ingest.sdk\n\nN = ingest.sdk.periods_in_day\n",
    ],
)
def test_period_helpers_need_a_period_indexed_dataset(
    tmp_path: Path, code: str
) -> None:
    files = {"scraper.py": code, "source.yaml": PERIOD_MANIFEST.format(a="false")}
    (v,) = make(tmp_path, files)
    assert "period_indexed: true" in v and "scraper.py:" in v
    (tmp_path / "demo" / "source.yaml").write_text(PERIOD_MANIFEST.format(a="true"))
    assert lint_sources(tmp_path) == []
