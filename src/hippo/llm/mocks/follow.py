"""Mock builder that reads the spec it was given. Model id
``follow:<default dir>[,<marker>=<dir>...]``.

The first turn runs ``cat SPEC.md``. Every later turn replays one script directory, as
the ``script:`` mock does: the directory of the first marker found in the spec text, or
the default directory when the spec holds none. It stands in for "the builder does what
the spec says" in a mock experiment: a mock writer plants the marker, and the build
changes with it. The reply depends only on the conversation, so the mock is stateless.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from hippo.llm.base import LLMResponse, ToolCall
from hippo.llm.mock import make_response


def _script(arg: str, spec_text: str) -> Path:
    default, *marked = arg.split(",")
    for pair in marked:
        marker, sep, directory = pair.partition("=")
        if not sep or not marker or not directory:
            raise ValueError(
                f"mock builder model must look like 'follow:<dir>[,<marker>=<dir>...]', "
                f"got 'follow:{arg}'"
            )
        if marker in spec_text:
            return Path(directory)
    return Path(default)


def _files(root: Path) -> list[tuple[str, str]]:
    if not root.is_dir():
        raise FileNotFoundError(f"mock build script directory not found: {root}")
    return [
        (str(p.relative_to(root)), p.read_text())
        for p in sorted(root.rglob("*"))
        if p.is_file() and "__pycache__" not in p.parts
    ]


def respond(
    arg: str, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None
) -> LLMResponse:
    turns = sum(1 for m in messages if m["role"] == "assistant")
    if turns == 0:
        call = ToolCall("mock_0", "bash", {"command": "cat SPEC.md"})
        return make_response("", "Reading the spec.", [call], "tool_use")
    # The second user message is the tool result that holds the spec text.
    users = [m for m in messages if m["role"] == "user"]
    files = _files(_script(arg, str(users[1]["content"])))
    step = turns - 1
    if step < len(files):
        path, body = files[step]
        call = ToolCall(f"mock_{turns}", "write_file", {"path": path, "content": body})
        return make_response(body, f"Writing {path}.", [call], "tool_use")
    if step == len(files):
        call = ToolCall(f"mock_{turns}", "bash", {"command": "ls -R ."})
        return make_response("", "Checking the workspace.", [call], "tool_use")
    return make_response("", "DONE", [], "end_turn")
