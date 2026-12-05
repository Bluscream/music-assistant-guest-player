"""Enforce the file (1000 lines) and function (200 lines) size limits on the provider package."""

from __future__ import annotations

import ast
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent.parent / "guest_player"
FILE_LIMIT = 1000
FUNCTION_LIMIT = 200


def _sources() -> list[Path]:
    return sorted(PACKAGE.rglob("*.py"))


def test_glob_matches_sources() -> None:
    names = {p.name for p in _sources()}
    assert {"__init__.py", "routes.py", "stream.py", "templates.py"} <= names


def test_no_file_exceeds_limit() -> None:
    over = [f"{p.name}: {n} lines" for p in _sources() if (n := len(p.read_text().splitlines())) > FILE_LIMIT]
    assert not over, f"files over {FILE_LIMIT} lines:\n" + "\n".join(over)


def test_no_function_exceeds_limit() -> None:
    over: list[str] = []
    for path in _sources():
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.end_lineno is not None:
                length = node.end_lineno - node.lineno + 1
                if length > FUNCTION_LIMIT:
                    over.append(f"{path.name}:{node.lineno} {node.name}: {length} lines")
    assert not over, f"functions over {FUNCTION_LIMIT} lines:\n" + "\n".join(over)
