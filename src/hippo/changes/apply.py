"""Lay a change request over a task: its reference, its hidden tests, its test ids.

The merged directories are host-side scratch copies that only ever get copied into a
sandbox; nothing here runs reference code or tests.
"""

from __future__ import annotations

import shutil
import tempfile
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path

from hippo.changes.model import ChangeRequest
from hippo.store import digest, hash_dir
from hippo.tasks import Task

_IGNORE = shutil.ignore_patterns("__pycache__")


@contextmanager
def _layered(base: Path, overlay: Path) -> Iterator[Path]:
    with tempfile.TemporaryDirectory(prefix="hippo-cr-") as tmp:
        dest = Path(tmp) / "merged"
        shutil.copytree(base, dest, ignore=_IGNORE)
        if overlay.is_dir():
            shutil.copytree(overlay, dest, dirs_exist_ok=True, ignore=_IGNORE)
        yield dest


def overlaid_reference(task: Task, cr: ChangeRequest) -> AbstractContextManager[Path]:
    """``reference/`` with the CR's ``reference_overlay/`` laid over it."""
    return _layered(task.reference_dir, cr.overlay_dir)


def merged_tests(task: Task, cr: ChangeRequest) -> AbstractContextManager[Path]:
    """The hidden tests with the CR's test files added, replacing same-named ones."""
    return _layered(task.tests_dir, cr.tests_dir)


def superseded_tests(task: Task, cr: ChangeRequest) -> set[str]:
    """Original test ids the CR removed, or whose file the CR replaced."""
    original = {t for f in task.facts for t in f.test_ids}
    replaced_files = (
        {p.name for p in cr.tests_dir.rglob("*.py") if (task.tests_dir / p.name).exists()}
        if cr.tests_dir.is_dir()
        else set()
    )
    removed = set(cr.meta.removed_test_ids)
    return {t for t in original if t in removed or t.partition("::")[0] in replaced_files}


def grading_hash(cr: ChangeRequest) -> str:
    """Everything that decides a CR's grade; for the grade stage's artifact key."""
    return digest(
        {
            "meta": cr.meta.model_dump(),
            "facts": [f.model_dump() for f in cr.facts],
            "tests": hash_dir(cr.tests_dir) if cr.tests_dir.is_dir() else "",
        }
    )
