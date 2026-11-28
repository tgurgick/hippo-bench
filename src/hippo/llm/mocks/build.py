"""Mock builder (``build:<spec>``) that can ask questions and carry on into a CR phase.

``<spec>`` is ``key=value`` pairs joined by commas::

    build:initial=<dir>[,cr=<dir>][,questions=<file>]

* ``initial``: every file under it is written in the initial build, one per turn, then
  the workspace is listed, then DONE (the same script as the core ``script:`` mock).
* ``questions``: a text file, one question per line. They are asked first, one per
  turn, but only when the ``ask_stakeholder`` tool is on offer.
* ``cr``: every file under it is written after the change request arrives, then DONE.

The reply depends only on the conversation, so the mock is stateless. The change request
is recognised as the last user message after the first that carries plain text: tool
results never do.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from hippo.llm.base import LLMResponse, ToolCall
from hippo.llm.mock import make_response

ASK_TOOL = "ask_stakeholder"
KEYS = {"initial", "cr", "questions"}


def _parse(arg: str) -> dict[str, Path]:
    pairs = dict(part.partition("=")[::2] for part in arg.split(","))
    if "initial" not in pairs or not set(pairs) <= KEYS:
        raise ValueError(
            f"mock builder model must look like 'build:initial=<dir>[,cr=<dir>]"
            f"[,questions=<file>]', got 'build:{arg}'"
        )
    return {k: Path(v) for k, v in pairs.items()}


def _files(root: Path) -> list[tuple[str, str]]:
    if not root.is_dir():
        raise FileNotFoundError(f"mock build script directory not found: {root}")
    return [
        (str(p.relative_to(root)), p.read_text())
        for p in sorted(root.rglob("*"))
        if p.is_file() and "__pycache__" not in p.parts
    ]


def _has_text(message: dict[str, Any]) -> bool:
    content = message["content"]
    if isinstance(content, str):
        return True
    return any(isinstance(b, dict) and b.get("type") == "text" for b in content)


def _cr_start(messages: list[dict[str, Any]]) -> int | None:
    """Index of the user message that delivered the change request, if one has."""
    for i in range(len(messages) - 1, 0, -1):
        if messages[i]["role"] == "user" and _has_text(messages[i]):
            return i
    return None


def _write(step: int, path: str, body: str) -> LLMResponse:
    call = ToolCall(f"mock_{step}", "write_file", {"path": path, "content": body})
    return make_response(body, f"Writing {path}.", [call], "tool_use")


def respond(
    arg: str, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None
) -> LLMResponse:
    spec = _parse(arg)
    total = sum(1 for m in messages if m["role"] == "assistant")
    done = make_response("", "DONE", [], "end_turn")

    start = _cr_start(messages)
    if start is not None:
        files = _files(spec["cr"]) if "cr" in spec else []
        step = sum(1 for m in messages[start:] if m["role"] == "assistant")
        return _write(total, *files[step]) if step < len(files) else done

    questions: list[str] = []
    if "questions" in spec and any(t["name"] == ASK_TOOL for t in tools or []):
        questions = [q for q in spec["questions"].read_text().splitlines() if q.strip()]
    if total < len(questions):
        call = ToolCall(f"mock_{total}", ASK_TOOL, {"question": questions[total]})
        return make_response("", "Asking the stakeholder.", [call], "tool_use")
    files = _files(spec["initial"])
    step = total - len(questions)
    if step < len(files):
        return _write(total, *files[step])
    if step == len(files):
        call = ToolCall(f"mock_{total}", "bash", {"command": "ls -R ."})
        return make_response("", "Checking the workspace.", [call], "tool_use")
    return done
