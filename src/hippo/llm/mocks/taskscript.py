"""Mock builder for several tasks at once. Model id
``taskscript:<tasks root>|<build subdir>[|<change-request subdir>]``.

An experiment names its builders once for every task, but a scripted build is one
task's code. This mock finds out which task it is building the way a real builder
would: its first turn reads the end of ``SPEC.md``, and the task under ``<tasks root>``
whose ``interface.md`` appears there (the verbatim appendix) is the one. It then replays
``<task>/<build subdir>`` like ``build:initial=...``, and ``<task>/<change-request
subdir>`` after a change request.

Example: ``taskscript:pilot_tasks|reference|changes/cr1/reference_overlay``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from hippo.llm.base import LLMResponse, ToolCall
from hippo.llm.mock import make_response
from hippo.llm.mocks import build

READ_SPEC = "tail -c 8000 SPEC.md"
READ_ID = "mock_read_spec"


def _task_dir(root: Path, spec_tail: str) -> Path:
    for interface in sorted(root.glob("*/interface.md")):
        if interface.read_text().strip() in spec_tail:
            return interface.parent
    raise ValueError(
        f"mock builder 'taskscript': no task under {root} has its interface.md at the end "
        "of SPEC.md; it needs interface_policy 'verbatim_appendix' and unobfuscated tasks"
    )


def respond(
    arg: str, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None
) -> LLMResponse:
    root, _, subdirs = arg.partition("|")
    initial, _, change = subdirs.partition("|")
    if not root or not initial:
        raise ValueError(
            "mock builder model must look like 'taskscript:<tasks root>|<build subdir>"
            f"[|<change-request subdir>]', got 'taskscript:{arg}'"
        )
    if len(messages) < 3:
        call = ToolCall(READ_ID, "bash", {"command": READ_SPEC})
        return make_response("", "Reading the spec.", [call], "tool_use")
    spec_tail = str(messages[2]["content"][0]["content"])
    task = _task_dir(Path(root), spec_tail)
    script = f"initial={task / initial}" + (f",cr={task / change}" if change else "")
    # The scripted build sees the conversation without the turn that read the spec.
    return build.respond(script, system, [messages[0], *messages[3:]], tools)
