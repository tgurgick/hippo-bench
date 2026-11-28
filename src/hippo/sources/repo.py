"""The ``repo`` source: any git repo at a pinned commit, plus a test command."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

from hippo.sources.base import TaskMeta, write_meta
from hippo.sources.testscan import collect_tests, whitebox_files


class RepoSource(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    repo_url: str
    commit: str = Field(pattern=r"^[0-9a-f]{40}$", description="Full SHA; never a branch.")
    language: str = "python"
    test_cmd: str
    entrypoints: list[str] = Field(default_factory=list)
    hidden_test_paths: list[str] = Field(min_length=1)
    license: str | None = None
    source: str = "repo"

    def ingest(self, tasks_dir: Path) -> Path:
        return ingest_repo(self, tasks_dir)


def load_repo_source(path: Path) -> RepoSource:
    return RepoSource.model_validate(yaml.safe_load(Path(path).read_text()))


def _git(cwd: Path, *args: str) -> str:
    out = subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)
    return out.stdout.strip()


def _checkout(repo_url: str, commit: str, dest: Path) -> None:
    dest.mkdir(parents=True)
    _git(dest, "init", "-q")
    _git(dest, "remote", "add", "origin", repo_url)
    try:
        _git(dest, "fetch", "-q", "--depth", "1", "origin", commit)
    except subprocess.CalledProcessError:
        _git(dest, "fetch", "-q", "origin")  # servers that refuse fetching a bare SHA
    # Hooks and filters from the fetched repo never run: nothing is executed from it here.
    _git(dest, "-c", "core.hooksPath=/dev/null", "checkout", "-q", "--detach", commit)
    if _git(dest, "rev-parse", "HEAD") != commit:
        raise RuntimeError(f"checkout of {repo_url} did not land on {commit}")


def split_checkout(checkout: Path, hidden: list[str], task_root: Path) -> None:
    """Copy a checkout into ``reference/`` (everything else) and ``tests/`` (hidden paths)."""
    hidden_paths = [(checkout / h).resolve() for h in hidden]
    for h, p in zip(hidden, hidden_paths, strict=True):
        if not p.exists() or not p.is_relative_to(checkout.resolve()):
            raise FileNotFoundError(f"hidden test path {h!r} not found in the repo")

    def is_hidden(p: Path) -> bool:
        return any(p == h or h in p.parents for h in hidden_paths)

    reference, tests = task_root / "reference", task_root / "tests"
    for src in sorted(checkout.rglob("*")):
        rel = src.relative_to(checkout)
        if ".git" in rel.parts or "__pycache__" in rel.parts or src.is_dir() or src.is_symlink():
            continue
        if is_hidden(src.resolve()):
            # One hidden directory becomes tests/ itself; several keep their repo paths.
            if len(hidden_paths) == 1 and hidden_paths[0].is_dir():
                dest = tests / src.resolve().relative_to(hidden_paths[0])
            else:
                dest = tests / rel
        else:
            dest = reference / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
    reference.mkdir(exist_ok=True)
    tests.mkdir(exist_ok=True)


def ingest_repo(src: RepoSource, tasks_dir: Path) -> Path:
    """Fetch the repo at its pinned commit and lay out ``tasks/<id>/``. Runs no repo code."""
    task_root = Path(tasks_dir) / src.id
    if task_root.exists():
        raise FileExistsError(f"{task_root} already exists; remove it to ingest again")
    with tempfile.TemporaryDirectory(prefix="hippo-ingest-") as tmp:
        checkout = Path(tmp) / "checkout"
        _checkout(src.repo_url, src.commit, checkout)
        staging = Path(tmp) / "task"
        staging.mkdir()
        split_checkout(checkout, src.hidden_test_paths, staging)
        if not collect_tests(staging / "tests"):
            raise ValueError(f"no tests found under {src.hidden_test_paths}")
        meta = TaskMeta(
            id=src.id,
            source=src.source,
            language=src.language,
            test_cmd=src.test_cmd,
            entrypoints=src.entrypoints,
            hidden_test_paths=src.hidden_test_paths,
            repo_url=src.repo_url,
            commit=src.commit,
            license=src.license,
            whitebox_tests=whitebox_files(staging / "tests", staging / "reference"),
        )
        write_meta(staging, meta)
        task_root.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(staging), task_root)
    return task_root
