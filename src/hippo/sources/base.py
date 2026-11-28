"""``task.yaml`` and the interface every task source implements."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

import yaml
from pydantic import BaseModel, ConfigDict, Field


class TaskMeta(BaseModel):
    """The contents of ``tasks/<task_id>/task.yaml``."""

    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[A-Za-z0-9_.-]+$")
    source: str = "fixture"
    language: str = "python"
    # Placeholders: {tests_dir}, {workspace}, {junit}. Runs with the tests dir as cwd.
    test_cmd: str
    entrypoints: list[str] = Field(default_factory=list)
    hidden_test_paths: list[str] = Field(default_factory=list)
    repo_url: str | None = None
    commit: str | None = None
    license: str | None = None
    # Test files that import the reference's own modules; reported separately (SPEC §3.1).
    whitebox_tests: list[str] = Field(default_factory=list)
    reference_passes: bool | None = None
    facts_approved: bool = False


def read_meta(task_root: Path) -> TaskMeta:
    return TaskMeta.model_validate(yaml.safe_load((Path(task_root) / "task.yaml").read_text()))


def write_meta(task_root: Path, meta: TaskMeta) -> None:
    text = yaml.safe_dump(meta.model_dump(mode="json"), sort_keys=False)
    (Path(task_root) / "task.yaml").write_text(text)


class TaskSource(Protocol):
    """Writes ``task.yaml``, ``reference/`` and ``tests/`` under ``tasks_dir/<id>/``."""

    def ingest(self, tasks_dir: Path) -> Path: ...
