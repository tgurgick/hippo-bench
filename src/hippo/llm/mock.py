"""Deterministic stand-in for a model. Makes no network calls and costs nothing.

Two behaviours, chosen by the request:

* No tools (render): echo the text between ``<skeleton>`` tags, so a rendered spec is
  the format's own skeleton.
* No tools, model ``verdict:yes`` or ``verdict:no`` (judge): a fixed JSON verdict.
* Tools, model ``extract:<task dir>`` (extraction agent): replays that directory's
  ``goals.json`` and ``facts.jsonl`` through the agent's tools, proposing every
  goal-implied fact as a candidate.
* Tools (build): the model id is ``script:<dir>``. Each turn writes the next file from
  that directory with ``write_file``, then lists the workspace, then says DONE. The
  reply depends only on how many assistant turns the conversation already holds, so the
  mock is stateless and safe to share.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import re
from pathlib import Path
from typing import Any

from hippo.llm.base import LLMResponse, ToolCall, Usage

SCRIPT_PREFIX = "script:"
EXTRACT_PREFIX = "extract:"
VERDICT_PREFIX = "verdict:"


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
        if model.startswith(VERDICT_PREFIX):
            yes = model == VERDICT_PREFIX + "yes"
            reply = {"agree": yes, "verdict": "surface" if yes else "behavior", "reason": "mock"}
            return make_response("", json.dumps(reply), [], "end_turn")
        kind = model.partition(":")[0]
        if ":" in model and importlib.util.find_spec(f"hippo.llm.mocks.{kind}") is not None:
            # A stage's own mock mode: hippo/llm/mocks/<kind>.py exposes
            # respond(arg, system, messages, tools) -> LLMResponse.
            module = importlib.import_module(f"hippo.llm.mocks.{kind}")
            return module.respond(model.partition(":")[2], system, messages, tools)
        if not tools:
            return self._render(messages)
        if model.startswith(EXTRACT_PREFIX):
            return self._extract(Path(model[len(EXTRACT_PREFIX) :]), messages)
        return self._build(model, messages)

    def _extract(self, root: Path, messages: list[dict[str, Any]]) -> LLMResponse:
        step = sum(1 for m in messages if m["role"] == "assistant")
        if step == 0:
            call = ToolCall("mock_0", "list_dir", {"path": "."})
        elif step == 1:
            goals = json.loads((root / "goals.json").read_text())
            call = ToolCall("mock_1", "set_goals", {"goals": goals})
        elif step == 2:
            facts = []
            for line in (root / "facts.jsonl").read_text().splitlines():
                if line.strip():
                    fact = json.loads(line)
                    fact["goal_implied_candidate"] = fact.pop("goal_implied", False)
                    facts.append(fact)
            call = ToolCall("mock_2", "add_facts", {"facts": facts})
        elif step == 3:
            call = ToolCall("mock_3", "finish", {})
        else:
            return make_response("", "DONE", [], "end_turn")
        return make_response("", f"Calling {call.name}.", [call], "tool_use")

    def _render(self, messages: list[dict[str, Any]]) -> LLMResponse:
        content = messages[-1]["content"]
        text = content if isinstance(content, str) else str(content)
        m = re.search(r"<skeleton>\n?(.*?)\n?</skeleton>", text, re.S)
        out = m.group(1) if m else text
        return make_response(text, out, [], "end_turn")

    def _build(self, model: str, messages: list[dict[str, Any]]) -> LLMResponse:
        files = _script_files(model)
        step = sum(1 for m in messages if m["role"] == "assistant")
        if step < len(files):
            path, body = files[step]
            call = ToolCall(f"mock_{step}", "write_file", {"path": path, "content": body})
            return make_response(body, f"Writing {path}.", [call], "tool_use")
        if step == len(files):
            call = ToolCall(f"mock_{step}", "bash", {"command": "ls -R ."})
            return make_response("", "Checking the workspace.", [call], "tool_use")
        return make_response("", "DONE", [], "end_turn")


def make_response(prompt: str, text: str, calls: list[ToolCall], stop: str) -> LLMResponse:
    raw: list[Any] = [{"type": "text", "text": text}]
    raw += [{"type": "tool_use", "id": c.id, "name": c.name, "input": c.input} for c in calls]
    usage = Usage(input_tokens=len(prompt) // 4, output_tokens=len(text) // 4 + 1)
    return LLMResponse(text=text, tool_calls=calls, usage=usage, stop_reason=stop, raw_content=raw)
