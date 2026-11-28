"""The ``bare`` builder's three tools and how each runs in the sandbox."""

from __future__ import annotations

from typing import Any

from hippo.llm.base import ToolCall
from hippo.sandbox.base import Sandbox

TOOL_OUTPUT_LIMIT = 10_000

TOOLS: list[dict[str, Any]] = [
    {
        "name": "bash",
        "description": "Run a shell command in /workspace and return its output.",
        "input_schema": {
            "type": "object",
            "properties": {"command": {"type": "string"}},
            "required": ["command"],
        },
    },
    {
        "name": "write_file",
        "description": "Create or overwrite a file. Relative paths are under /workspace.",
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
            "required": ["path", "content"],
        },
    },
    {
        "name": "str_replace",
        "description": "Replace one exact occurrence of a string in a file.",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "old": {"type": "string"},
                "new": {"type": "string"},
            },
            "required": ["path", "old", "new"],
        },
    },
]


def run_tool(sandbox: Sandbox, call: ToolCall) -> tuple[str, bool]:
    """Run one tool call. Returns (output, is_error)."""
    args = call.input
    try:
        if call.name == "bash":
            res = sandbox.exec(str(args["command"]), timeout_s=120)
            return f"exit code {res.exit_code}\n{res.output}", False
        if call.name == "write_file":
            sandbox.write_text(str(args["path"]), str(args["content"]))
            return f"wrote {args['path']}", False
        if call.name == "str_replace":
            text = sandbox.read_text(str(args["path"]))
            count = text.count(str(args["old"]))
            if count != 1:
                return f"expected exactly one match for 'old', found {count}", True
            sandbox.write_text(str(args["path"]), text.replace(str(args["old"]), str(args["new"])))
            return f"edited {args['path']}", False
        return f"unknown tool {call.name}", True
    except (KeyError, FileNotFoundError, OSError) as e:
        return f"tool error: {type(e).__name__}: {e}", True


def clip(text: str) -> str:
    """Cap a tool's output so one noisy command cannot fill the context."""
    if len(text) <= TOOL_OUTPUT_LIMIT:
        return text
    return text[:TOOL_OUTPUT_LIMIT] + f"\n[output clipped at {TOOL_OUTPUT_LIMIT} characters]"
