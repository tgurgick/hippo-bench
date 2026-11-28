"""Builders: agents that turn a spec into a workspace.

A builder is a function: ``run_bare_build`` or ``run_claude_code_build``. Each turns one
spec into a workspace inside a sandbox the caller owns and writes the same artifacts
into ``run_dir``: ``transcript.jsonl``, ``usage.json``, ``final_tree.txt``,
``workspace/`` and the host-side ``snapshots/`` git repo. ``pipeline/build.py`` picks
one by the configured builder's name.
"""

from hippo.builders.bare import BuildResult, run_bare_build
from hippo.builders.claude_code import run_claude_code_build

__all__ = ["BuildResult", "run_bare_build", "run_claude_code_build"]
