"""Static lint of source folders, run by `ingest lint-sources` before any test.

It parses every file under sources/<id>/ with `ast` and `tokenize` and never imports or
runs it, so a source cannot influence it. It checks: imports come from a short
allowlist, no `eval`/`exec`/`open`/`__import__` and friends, no comment that switches
off ruff or mypy (`noqa`, `type: ignore`, ...), no symlinks, and the folder holds only
the files a source needs (no conftest.py, no nested tests).

What it guarantees: imports outside the allowlist, the listed builtins, suppression
comments and stray files are rejected with a message naming the line. What it does
not: it is not a sandbox. Allowed modules can still touch the filesystem (`gzip.open`
and `zipfile.ZipFile` take paths), and determined obfuscation gets past any static
check; that is a job for human review and the path-scope check on pull requests.
"""

import ast
import io
import re
import tokenize
from pathlib import Path

import yaml

# Adding a module here is a shared-code change to this file, reviewed as such.
STDLIB_ALLOWED = frozenset(
    {
        "base64",
        "binascii",
        "collections",
        "csv",
        "dataclasses",
        "datetime",
        "decimal",
        "enum",
        "functools",
        "gzip",
        "html",
        "io",
        "itertools",
        "json",
        "math",
        "re",
        "string",
        "struct",
        "textwrap",
        "typing",
        "zipfile",
        "zoneinfo",
    }
)
# Submodules allowed although their package is not (xml.sax itself parses unsafely).
MODULES_ALLOWED = frozenset({"xml.sax.saxutils"})
FORBIDDEN_CALLS = frozenset(
    {
        "__import__",
        "eval",
        "exec",
        "compile",
        "open",
        "globals",
        "vars",
        "breakpoint",
    }
)
PERIOD_HELPERS = frozenset({"period_start_utc", "periods_in_day"})
DATA_SUFFIXES = (".raw", ".meta.json", ".json", ".gitkeep")
# Comments that make ruff or mypy skip a line or a file.
SUPPRESSION = re.compile(
    r"\bnoqa\b|\b(?:ruff|flake8|mypy)\s*:|\btype\s*:\s*ignore", re.I
)


def _import_problem(module: str, level: int) -> str | None:
    if level:
        return (
            None if level == 1 else "relative import must stay inside the source folder"
        )
    top = module.split(".")[0]
    if module in MODULES_ALLOWED or top in STDLIB_ALLOWED:
        return None
    if module == "ingest.sdk" or top in {"defusedxml", "__future__"}:
        return None
    if top == "ingest":
        return f"'{module}' is not allowed: import from the package `ingest.sdk` only"
    return (
        f"'{module}' is not on the source allowlist; extending the list is a "
        "shared-code change to src/ingest/devtools/source_lint.py"
    )


def _declares_period_indexed(folder: Path) -> bool:
    try:
        datasets = yaml.safe_load((folder / "source.yaml").read_text())["datasets"]
        return any(d.get("period_indexed") is True for d in datasets.values())
    except (OSError, yaml.YAMLError, TypeError, KeyError, AttributeError):
        return True  # an unreadable manifest is reported by the manifest checks


def _lint_code(path: Path, period_indexed: bool = True) -> list[str]:
    text = path.read_text()
    try:
        tree = ast.parse(text, filename=str(path))
    except SyntaxError as e:
        return [f"{path}:{e.lineno or 1}: syntax error: {e.msg}"]
    out: list[str] = [
        f"{path}:{t.start[0]}: suppression comment {t.string!r} is not allowed in a "
        "source; fix what the check reports instead (or stop and ask)"
        for t in tokenize.generate_tokens(io.StringIO(text).readline)
        if t.type == tokenize.COMMENT and SUPPRESSION.search(t.string)
    ]

    def add(node: ast.AST, message: str) -> None:
        out.append(f"{path}:{getattr(node, 'lineno', 1)}: {message}")

    if path.name == "__init__.py":
        for stmt in tree.body:
            if not (
                isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant)
            ):
                add(stmt, "__init__.py must be empty: no statements, only a docstring")
    helpers = sorted(
        getattr(node, "lineno", 1)
        for node in ast.walk(tree)
        if (isinstance(node, ast.Name) and node.id in PERIOD_HELPERS)
        or (isinstance(node, ast.Attribute) and node.attr in PERIOD_HELPERS)
        or (isinstance(node, ast.alias) and node.name in PERIOD_HELPERS)
    )
    if helpers and not period_indexed:
        out.append(
            f"{path}:{helpers[0]}: uses period_start_utc/periods_in_day, but no "
            "dataset in source.yaml sets period_indexed: true. Set it on each "
            "dataset whose periods are numbered 1..N within a local day (then record "
            "a clock-change fixture)."
        )
    for node in ast.walk(tree):
        names: list[tuple[str, int]] = []
        if isinstance(node, ast.Import):
            names = [(a.name, 0) for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            # `from xml.sax import saxutils` names an allowed submodule.
            if module == "xml.sax" and {a.name for a in node.names} == {"saxutils"}:
                module = "xml.sax.saxutils"
            names = [(module, node.level)]
        for module, level in names:
            if problem := _import_problem(module, level):
                add(node, problem)
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in FORBIDDEN_CALLS
        ):
            add(node, f"call to {node.func.id}() is not allowed in a source")
        if isinstance(node, ast.Name) and node.id == "__builtins__":
            add(node, "use of __builtins__ is not allowed in a source")
    return out


def _lint_source(folder: Path) -> list[str]:
    out: list[str] = []
    period_indexed = _declares_period_indexed(folder)
    for path in sorted(folder.rglob("*")):
        rel = path.relative_to(folder)
        if path.is_symlink():
            out.append(f"{path}:1: symlink not allowed in a source folder: {rel}")
            continue
        if path.is_dir() or "__pycache__" in rel.parts:
            continue
        top = rel.parts[0]
        if top in ("fixtures", "expected"):
            ok = len(rel.parts) > 1 and path.name.endswith(DATA_SUFFIXES)
        else:
            ok = (
                len(rel.parts) == 1
                and (path.suffix == ".py" or path.name == "source.yaml")
                and path.name != "conftest.py"
            )
        if not ok:
            out.append(f"{path}:1: file not allowed in a source folder: {rel}")
        elif path.suffix == ".py":
            out += _lint_code(path, period_indexed)
    return out


def lint_sources(root: Path) -> list[str]:
    """Violations as `path:line: message`, for every source folder under `root`."""
    out: list[str] = []
    for f in sorted(root.iterdir()):
        if f.is_symlink():
            out.append(f"{f}:1: symlink not allowed under sources/")
        elif f.is_dir() and not f.name.startswith(("_", ".")):
            out += _lint_source(f)
    return out
