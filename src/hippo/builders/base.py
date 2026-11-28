"""The builder interface (SPEC §3.6) and what every builder shares.

A builder turns one spec into a workspace inside a sandbox the caller owns, and writes
the same artifacts into ``run_dir``: ``transcript.jsonl``, ``usage.json``,
``final_tree.txt``, ``workspace/`` and the host-side ``snapshots/`` git repo.
"""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from hippo.builders.bare import BuildResult, run_bare_build
from hippo.config import Budget
from hippo.llm.base import LLMClient
from hippo.sandbox.base import Sandbox


class Builder(Protocol):
    """One way of building. Model, client and proxy are fixed when it is constructed.

    ``seed`` is a replicate index (SPEC §1), not an API seed; builders accept it so a run
    can be labelled, and do not have to use it.
    """

    name: str

    def build(
        self,
        *,
        spec_text: str,
        sandbox: Sandbox,
        budget: Budget,
        run_dir: Path,
        seed: int = 0,
        snapshot_every: int = 5,
    ) -> BuildResult: ...


@dataclass
class BareBuilder:
    """The ``bare`` builder behind the shared interface."""

    llm: LLMClient
    model: str
    name: str = "bare"

    def build(
        self,
        *,
        spec_text: str,
        sandbox: Sandbox,
        budget: Budget,
        run_dir: Path,
        seed: int = 0,
        snapshot_every: int = 5,
    ) -> BuildResult:
        return run_bare_build(
            spec_text=spec_text,
            sandbox=sandbox,
            llm=self.llm,
            model=self.model,
            budget=budget,
            run_dir=run_dir,
            snapshot_every=snapshot_every,
        )


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=hippo", "-c", "user.email=hippo@localhost", *args],
        cwd=repo,
        check=True,
        capture_output=True,
    )


def snapshot_workspace(sandbox: Sandbox, repo: Path, turn: int) -> None:
    """Copy the workspace out from the host side and commit it to the snapshot repo.

    Same layout and commit message as the ``bare`` builder's snapshots, so trajectory
    and churn metrics read both alike. Nothing is written into the sandbox.
    """
    if not (repo / ".git").exists():
        repo.mkdir(parents=True, exist_ok=True)
        _git(repo, "init", "-q")
    for child in repo.iterdir():
        if child.name != ".git":
            shutil.rmtree(child) if child.is_dir() else child.unlink()
    sandbox.copy_out("workspace", repo / "workspace")
    # An agent-made .git is part of its work; rename it so ours does not treat it as a submodule.
    for nested in list((repo / "workspace").rglob(".git")):
        nested.rename(nested.with_name(".git_agent"))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "--allow-empty", "-m", f"turn {turn}")
