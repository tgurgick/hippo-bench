"""The builder interface (SPEC §3.6) and what every builder shares.

A builder turns one spec into a workspace inside a sandbox the caller owns, and writes
the same artifacts into ``run_dir``: ``transcript.jsonl``, ``usage.json``,
``final_tree.txt``, ``workspace/`` and the host-side ``snapshots/`` git repo.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from hippo.builders.bare import BuildResult, run_bare_build
from hippo.builders.snapshots import snapshot_workspace
from hippo.config import Budget
from hippo.llm.base import LLMClient
from hippo.sandbox.base import Sandbox

__all__ = ["BareBuilder", "BuildResult", "Builder", "snapshot_workspace"]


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
