"""Read a Python test tree without running it: list test ids and spot white-box files.

Ids use the grader's form: ``file.py::test_name`` or ``file.py::Class::test_name``.
Parametrized cases share their function's id.
"""

from __future__ import annotations

import ast
from pathlib import Path


def is_test_file(path: Path) -> bool:
    return path.suffix == ".py" and (path.name.startswith("test_") or path.stem.endswith("_test"))


def _test_files(tests_dir: Path) -> list[Path]:
    return sorted(
        p for p in tests_dir.rglob("*.py") if is_test_file(p) and "__pycache__" not in p.parts
    )


def _is_test_class(node: ast.ClassDef) -> bool:
    bases = {ast.unparse(b).split(".")[-1] for b in node.bases}
    return node.name.startswith("Test") or "TestCase" in bases


def _is_func(node: ast.AST) -> bool:
    return isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name.startswith("test")


def collect_tests(tests_dir: Path) -> list[str]:
    """Every test id under ``tests_dir``. Raises if two files would share ids."""
    ids: list[str] = []
    seen_files: dict[str, Path] = {}
    for path in _test_files(tests_dir):
        if path.name in seen_files:
            raise ValueError(
                f"two test files share the name {path.name!r} "
                f"({seen_files[path.name]} and {path}); test ids would collide"
            )
        seen_files[path.name] = path
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in tree.body:
            if _is_func(node):
                ids.append(f"{path.name}::{node.name}")  # type: ignore[attr-defined]
            elif isinstance(node, ast.ClassDef) and _is_test_class(node):
                ids += [
                    f"{path.name}::{node.name}::{m.name}"  # type: ignore[attr-defined]
                    for m in node.body
                    if _is_func(m)
                ]
    return ids


def _top_level_modules(reference_dir: Path) -> set[str]:
    """Importable names a test could reach into: top-level and ``src/`` packages/modules."""
    names: set[str] = set()
    for base in (reference_dir, reference_dir / "src"):
        if not base.is_dir():
            continue
        for child in base.iterdir():
            if child.is_dir() and any(child.glob("*.py")):
                names.add(child.name)
            elif child.suffix == ".py" and not is_test_file(child):
                names.add(child.stem)
    return names - {"setup", "conftest", "src"}


def whitebox_files(tests_dir: Path, reference_dir: Path) -> list[str]:
    """Test files (relative to ``tests_dir``) that import the reference's own modules."""
    internal = _top_level_modules(reference_dir)
    flagged: list[str] = []
    for path in sorted(p for p in tests_dir.rglob("*.py") if "__pycache__" not in p.parts):
        imported: set[str] = set()
        for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
            if isinstance(node, ast.Import):
                imported |= {a.name.split(".")[0] for a in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                imported.add(node.module.split(".")[0])
        if imported & internal:
            flagged.append(str(path.relative_to(tests_dir)))
    return flagged
