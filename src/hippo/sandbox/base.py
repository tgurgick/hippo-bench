"""The sandbox interface shared by the Docker sandbox and the local test double."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass
class ExecResult:
    exit_code: int
    output: str
    timed_out: bool = False


class Sandbox(Protocol):
    """A throwaway machine with a workspace directory.

    ``path(name)`` gives the in-sandbox location of a top-level directory or file, so
    callers never hard-code ``/workspace``.
    """

    def path(self, name: str) -> str: ...

    def exec(
        self,
        command: str,
        *,
        timeout_s: int = 120,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        on_output: Callable[[str], None] | None = None,
    ) -> ExecResult:
        """Run a shell command. ``on_output`` receives output chunks as they arrive."""
        ...

    def write_text(self, path: str, content: str) -> None: ...

    def read_text(self, path: str) -> str: ...

    def copy_in(self, host_dir: Path, name: str) -> str:
        """Copy a host directory to the top-level ``name``; return its in-sandbox path."""
        ...

    def copy_out(self, name: str, host_dir: Path) -> None:
        """Copy the top-level ``name`` out to ``host_dir``. Runs from the host side."""
        ...

    def close(self) -> None: ...
