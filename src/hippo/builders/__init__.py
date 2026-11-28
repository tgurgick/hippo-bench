"""Builders: agents that turn a spec into a workspace."""

from hippo.builders.bare import BuildResult, run_bare_build
from hippo.builders.base import BareBuilder, Builder
from hippo.builders.claude_code import ClaudeCodeBuilder, run_claude_code_build

__all__ = [
    "BareBuilder",
    "BuildResult",
    "Builder",
    "ClaudeCodeBuilder",
    "run_bare_build",
    "run_claude_code_build",
]
