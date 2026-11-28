"""The ``prdbench`` source. Not usable: see DECISIONS.md D-024.

The public PRDBench release (github.com/AGI-Eval-Official/PRDBench at 050bbcb) ships a
PRD and an evaluation plan per task but no reference implementation, and most of its
criteria are scored by an LLM judge. A task here needs a reference and a deterministic
test suite, so pilot tasks come through the ``repo`` source instead.
"""

from __future__ import annotations

from pathlib import Path

REASON = (
    "PRDBench publishes no reference implementations and most of its criteria need an "
    "LLM judge, so it cannot supply tasks (DECISIONS.md D-024). Use 'hippo ingest repo'."
)


class PRDBenchSource:
    def __init__(self, task_id: str) -> None:
        self.task_id = task_id

    def ingest(self, tasks_dir: Path) -> Path:
        raise NotImplementedError(REASON)
