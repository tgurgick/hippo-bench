"""Deterministic stand-in for a model. Makes no network calls and costs nothing.

Two behaviours, chosen by the request:

* No tools (render): echo the text between ``<skeleton>`` tags, so a rendered spec is
  the format's own skeleton.
* Tools (build): the model id is ``script:<dir>``. Each turn writes the next file from
  that directory with ``write_file``, then lists the workspace, then says DONE. The
  reply depends only on how many assistant turns the conversation already holds, so the
  mock is stateless and safe to share.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from hippo.llm.base import LLMResponse, ToolCall, Usage

SCRIPT_PREFIX = "script:"


def _script_files(model: str) -> list[tuple[str, str]]:
    if not model.startswith(SCRIPT_PREFIX):
        raise ValueError(f"mock builder model must look like 'script:<dir>', got {model!r}")
    root = Path(model[len(SCRIPT_PREFIX) :])
    if not root.is_dir():
        raise FileNotFoundError(f"mock build script directory not found: {root}")
    return [
        (str(p.relative_to(root)), p.read_text())
        for p in sorted(root.rglob("*"))
        if p.is_file() and "__pycache__" not in p.parts
    ]


class MockLLM:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []

    def complete(
        self,
        *,
        model: str,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 16000,
    ) -> LLMResponse:
        self.requests.append({"model": model, "system": system, "messages": messages})
        if not tools:
            return self._render(messages)
        return self._build(model, messages)

    def _render(self, messages: list[dict[str, Any]]) -> LLMResponse:
        content = messages[-1]["content"]
        text = content if isinstance(content, str) else str(content)
        m = re.search(r"<skeleton>\n?(.*?)\n?</skeleton>", text, re.S)
        out = m.group(1) if m else text
        return _response(text, out, [], "end_turn")

    def _build(self, model: str, messages: list[dict[str, Any]]) -> LLMResponse:
        files = _script_files(model)
        step = sum(1 for m in messages if m["role"] == "assistant")
        if step < len(files):
            path, body = files[step]
            call = ToolCall(f"mock_{step}", "write_file", {"path": path, "content": body})
            return _response(body, f"Writing {path}.", [call], "tool_use")
        if step == len(files):
            call = ToolCall(f"mock_{step}", "bash", {"command": "ls -R ."})
            return _response("", "Checking the workspace.", [call], "tool_use")
        return _response("", "DONE", [], "end_turn")


def _response(prompt: str, text: str, calls: list[ToolCall], stop: str) -> LLMResponse:
    raw: list[Any] = [{"type": "text", "text": text}]
    raw += [{"type": "tool_use", "id": c.id, "name": c.name, "input": c.input} for c in calls]
    usage = Usage(input_tokens=len(prompt) // 4, output_tokens=len(text) // 4 + 1)
    return LLMResponse(text=text, tool_calls=calls, usage=usage, stop_reason=stop, raw_content=raw)
