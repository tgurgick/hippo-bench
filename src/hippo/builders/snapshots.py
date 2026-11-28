"""Host-side workspace snapshots, shared by every builder."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from hippo.sandbox.base import Sandbox


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=hippo", "-c", "user.email=hippo@localhost", *args],
        cwd=repo,
        check=True,
        capture_output=True,
    )


def snapshot_workspace(sandbox: Sandbox, repo: Path, turn: int) -> None:
    """Copy the workspace out from the host side and commit it to the snapshot repo.

    Every builder uses the same layout and commit message, so trajectory and churn
    metrics read them alike. Nothing is written into the sandbox.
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
