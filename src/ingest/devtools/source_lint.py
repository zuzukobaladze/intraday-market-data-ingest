"""Static lint of source folders, run by `ingest lint-sources` before any test.

It parses every file under sources/<id>/ with `ast` and never imports or runs it, so
a source cannot influence it. It checks: imports come from a short allowlist, no
`eval`/`exec`/`open`/`__import__` and friends, and the folder holds only the files a
source needs (no conftest.py, no nested tests).

What it guarantees: the obvious ways of reaching the network, the filesystem, the
test suite or the platform from a source are rejected with a message naming the line.
What it does not: it raises the bar, it is not a sandbox. Determined obfuscation is a
job for human review and the path-scope check on pull requests.
"""

import ast
from pathlib import Path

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
DATA_SUFFIXES = (".raw", ".meta.json", ".json", ".gitkeep")


def _import_problem(module: str, level: int) -> str | None:
    if level:
        return (
            None if level == 1 else "relative import must stay inside the source folder"
        )
    top = module.split(".")[0]
    if module == "ingest.sdk" or top in {"defusedxml", "__future__"}:
        return None
    if top == "ingest":
        return f"'{module}' is not allowed: import from the package `ingest.sdk` only"
    if top in STDLIB_ALLOWED:
        return None
    return (
        f"'{module}' is not on the source allowlist; extending the list is a "
        "shared-code change to src/ingest/devtools/source_lint.py"
    )


def _lint_code(path: Path) -> list[str]:
    try:
        tree = ast.parse(path.read_text(), filename=str(path))
    except SyntaxError as e:
        return [f"{path}:{e.lineno or 1}: syntax error: {e.msg}"]
    out: list[str] = []

    def add(node: ast.AST, message: str) -> None:
        out.append(f"{path}:{getattr(node, 'lineno', 1)}: {message}")

    if path.name == "__init__.py":
        for stmt in tree.body:
            if not (
                isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant)
            ):
                add(stmt, "__init__.py must be empty: no statements, only a docstring")
    for node in ast.walk(tree):
        names: list[tuple[str, int]] = []
        if isinstance(node, ast.Import):
            names = [(a.name, 0) for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [(node.module or "", node.level)]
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
    for path in sorted(folder.rglob("*")):
        rel = path.relative_to(folder)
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
            out += _lint_code(path)
    return out


def lint_sources(root: Path) -> list[str]:
    """Violations as `path:line: message`, for every source folder under `root`."""
    folders = (p for p in sorted(root.iterdir()) if p.is_dir())
    return [
        v for f in folders if not f.name.startswith(("_", ".")) for v in _lint_source(f)
    ]
