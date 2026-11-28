"""The ``bare`` builder: a minimal agent loop with three tools.

The loop runs on the host and only tool calls execute in the sandbox, so no API key
ever enters it. Snapshots are copied out from the host side; nothing extra is written
into the sandbox.
"""

from __future__ import annotations

import json
import shlex
import shutil
import subprocess
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from hippo.config import Budget
from hippo.llm.base import LLMClient, ToolCall, Usage
from hippo.sandbox.base import Sandbox
from hippo.store import hash_text

SYSTEM_TEMPLATE = (Path(__file__).parent / "system.md").read_text().strip()
SYSTEM_HASH = hash_text(SYSTEM_TEMPLATE)
FIRST_MESSAGE = "Begin."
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


@dataclass
class BuildResult:
    exit_reason: str
    turns: int
    usage: Usage
    wall_s: float
    snapshots: int


def _run_tool(sandbox: Sandbox, call: ToolCall) -> tuple[str, bool]:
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


def _clip(text: str) -> str:
    if len(text) <= TOOL_OUTPUT_LIMIT:
        return text
    return text[:TOOL_OUTPUT_LIMIT] + f"\n[output clipped at {TOOL_OUTPUT_LIMIT} characters]"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=hippo", "-c", "user.email=hippo@localhost", *args],
        cwd=repo,
        check=True,
        capture_output=True,
    )


def _snapshot(sandbox: Sandbox, repo: Path, turn: int) -> None:
    """Copy the workspace out and commit it to the host-side snapshot repo."""
    if not (repo / ".git").exists():
        repo.mkdir(parents=True, exist_ok=True)
        _git(repo, "init", "-q")
    for child in repo.iterdir():
        if child.name != ".git":
            shutil.rmtree(child) if child.is_dir() else child.unlink()
    sandbox.copy_out("workspace", repo / "workspace")
    # An agent-made .git is part of its work; rename it so ours does not treat it as a submodule.
    for nested in list((repo / "workspace").rglob(".git")):
        nested.rename(nested.with_name(".git_agent"))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "--allow-empty", "-m", f"turn {turn}")


def _jsonable(obj: Any) -> Any:
    return obj.model_dump() if hasattr(obj, "model_dump") else str(obj)


def run_bare_build(
    *,
    spec_text: str,
    sandbox: Sandbox,
    llm: LLMClient,
    model: str,
    budget: Budget,
    run_dir: Path,
    snapshot_every: int = 5,
) -> BuildResult:
    """Run one build into ``run_dir``; the caller owns the sandbox's lifetime."""
    sandbox.write_text("SPEC.md", spec_text)
    system = SYSTEM_TEMPLATE.format(max_turns=budget.max_turns)
    messages: list[dict[str, Any]] = [{"role": "user", "content": FIRST_MESSAGE}]
    usage = Usage()
    start = time.monotonic()
    snap_repo = run_dir / "snapshots"
    snapshots = 0
    turns = 0
    exit_reason = "budget_turns"

    with (run_dir / "transcript.jsonl").open("w") as transcript:

        def record(event: dict[str, Any]) -> None:
            transcript.write(json.dumps(event, default=_jsonable) + "\n")

        record({"type": "system", "text": system})
        record({"type": "user", "text": FIRST_MESSAGE})
        while turns < budget.max_turns:
            if time.monotonic() - start > budget.max_wall_clock_s:
                exit_reason = "timeout"
                break
            if usage.output_tokens >= budget.max_output_tokens:
                exit_reason = "budget_tokens"
                break
            if usage.cost_usd >= budget.max_cost_usd:
                exit_reason = "budget_cost"
                break
            try:
                resp = llm.complete(model=model, system=system, messages=messages, tools=TOOLS)
            except Exception as e:  # noqa: BLE001 - a provider failure ends the build, graded as-is
                record({"type": "error", "error": f"{type(e).__name__}: {e}"})
                exit_reason = "error"
                break
            turns += 1
            usage.add(resp.usage)
            record(
                {
                    "type": "assistant",
                    "turn": turns,
                    "content": resp.raw_content,
                    "stop_reason": resp.stop_reason,
                    "usage": asdict(resp.usage),
                }
            )
            messages.append({"role": "assistant", "content": resp.raw_content})
            if resp.stop_reason == "refusal":
                exit_reason = "error"
                break
            if not resp.tool_calls:
                exit_reason = "done"
                break
            results = []
            for call in resp.tool_calls:
                out, is_error = _run_tool(sandbox, call)
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": call.id,
                        "content": _clip(out),
                        "is_error": is_error,
                    }
                )
            record({"type": "tool_results", "turn": turns, "content": results})
            messages.append({"role": "user", "content": results})
            if turns % snapshot_every == 0:
                _snapshot(sandbox, snap_repo, turns)
                snapshots += 1

    _snapshot(sandbox, snap_repo, turns)
    snapshots += 1
    sandbox.copy_out("workspace", run_dir / "workspace")
    tree = sandbox.exec(f"find {shlex.quote(sandbox.path('workspace'))} -type f | sort")
    (run_dir / "final_tree.txt").write_text(tree.output)
    result = BuildResult(exit_reason, turns, usage, round(time.monotonic() - start, 2), snapshots)
    (run_dir / "usage.json").write_text(
        json.dumps(
            {
                "input_tokens": usage.input_tokens,
                "output_tokens": usage.output_tokens,
                "cost_usd": round(usage.cost_usd, 6),
                "turns": turns,
                "wall_s": result.wall_s,
                "exit_reason": exit_reason,
                "snapshots": snapshots,
            },
            indent=2,
        )
    )
    return result
