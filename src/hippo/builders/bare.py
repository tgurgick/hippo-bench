"""The ``bare`` builder: a minimal agent loop with three tools.

The loop runs on the host and only tool calls execute in the sandbox, so no API key
ever enters it. Snapshots are copied out from the host side; nothing extra is written
into the sandbox.

Two optional extras, both off by default: clarify mode adds an ``ask_stakeholder`` tool
answered on the host, and a change request continues the same conversation after the
initial build with its own budget.
"""

from __future__ import annotations

import json
import shlex
import shutil
import subprocess
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from hippo.changes.phase import CR_DIR, CRPhase
from hippo.config import Budget
from hippo.llm.base import LLMClient, ToolCall, Usage
from hippo.sandbox.base import Sandbox
from hippo.stakeholder.agent import ASK_TOOL_NAME, LOG_NAME, Stakeholder, append_log, ask_tool
from hippo.store import digest, hash_text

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


# Everything the builder is shown besides the spec. The stakeholder tool is hashed with a
# fixed question cap; the real cap comes from the experiment config, which is keyed too.
BUILDER_HASH = digest(
    {
        "system": SYSTEM_TEMPLATE,
        "first_message": FIRST_MESSAGE,
        "tools": TOOLS,
        "ask_tool": ask_tool(1),
    }
)


@dataclass
class PhaseResult:
    exit_reason: str
    turns: int
    usage: Usage
    wall_s: float


@dataclass
class BuildResult:
    """The initial build. ``usage`` and ``turns`` never include the change request's."""

    exit_reason: str
    turns: int
    usage: Usage
    wall_s: float
    snapshots: int
    change_request: PhaseResult | None = None


@dataclass
class _Session:
    """One builder conversation, shared by the initial build and the change request."""

    sandbox: Sandbox
    llm: LLMClient
    model: str
    system: str
    tools: list[dict[str, Any]]
    messages: list[dict[str, Any]]
    record: Callable[[dict[str, Any]], None]
    run_dir: Path
    snapshot_every: int
    clarify: Stakeholder | None
    turn: int = 0
    snapshots: int = 0

    def snapshot(self) -> None:
        _snapshot(self.sandbox, self.run_dir / "snapshots", self.turn)
        self.snapshots += 1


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


def _ask(s: _Session, stakeholder: Stakeholder, call: ToolCall) -> tuple[str, bool, float]:
    """Put one question to the stakeholder and log it. Returns (output, is_error, cost)."""
    if "question" not in call.input:
        return "tool error: 'question' is required", True, 0.0
    qa = stakeholder.ask(str(call.input["question"]), s.turn)
    append_log(s.run_dir, qa)
    return qa.answer, qa.refused, qa.cost_usd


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


def _run_phase(s: _Session, budget: Budget) -> PhaseResult:
    """Run the agent loop until it finishes or ``budget`` runs out."""
    usage = Usage()
    start = time.monotonic()
    turns = 0
    exit_reason = "budget_turns"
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
        # A provider or transport failure propagates: the caller's store writer discards
        # the run, so the cell is retried instead of being graded as a failed build.
        resp = s.llm.complete(model=s.model, system=s.system, messages=s.messages, tools=s.tools)
        turns += 1
        s.turn += 1
        usage.add(resp.usage)
        s.record(
            {
                "type": "assistant",
                "turn": s.turn,
                "content": resp.raw_content,
                "stop_reason": resp.stop_reason,
                "usage": asdict(resp.usage),
            }
        )
        s.messages.append({"role": "assistant", "content": resp.raw_content})
        if resp.stop_reason == "refusal":
            exit_reason = "error"
            break
        if not resp.tool_calls:
            exit_reason = "done"
            break
        results = []
        for call in resp.tool_calls:
            if call.name == ASK_TOOL_NAME and s.clarify is not None:
                # The stakeholder's spend counts against this build's cost budget.
                out, is_error, cost = _ask(s, s.clarify, call)
                usage.cost_usd += cost
            else:
                out, is_error = _run_tool(s.sandbox, call)
            results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": call.id,
                    "content": _clip(out),
                    "is_error": is_error,
                }
            )
        s.record({"type": "tool_results", "turn": s.turn, "content": results})
        s.messages.append({"role": "user", "content": results})
        if s.turn % s.snapshot_every == 0:
            s.snapshot()
    return PhaseResult(exit_reason, turns, usage, round(time.monotonic() - start, 2))


def _usage_json(phase: PhaseResult, **extra: Any) -> str:
    return json.dumps(
        {
            "input_tokens": phase.usage.input_tokens,
            "output_tokens": phase.usage.output_tokens,
            "cost_usd": round(phase.usage.cost_usd, 6),
            "turns": phase.turns,
            "wall_s": phase.wall_s,
            "exit_reason": phase.exit_reason,
            **extra,
        },
        indent=2,
    )


def _add_user_text(messages: list[dict[str, Any]], text: str) -> None:
    """Add a user message, folding it into a trailing user turn so roles keep alternating."""
    block = {"type": "text", "text": text}
    last = messages[-1]
    if last["role"] != "user":
        messages.append({"role": "user", "content": text})
    elif isinstance(last["content"], str):
        last["content"] = [{"type": "text", "text": last["content"]}, block]
    else:
        last["content"] = [*last["content"], block]


def _run_change_request(s: _Session, cr: CRPhase, initial_exit: str) -> PhaseResult:
    """Continue the conversation with the CR text; write ``change_request/`` in the run dir."""
    out = s.run_dir / CR_DIR
    out.mkdir()
    start_turn = s.turn
    if initial_exit == "error":
        # The model refused during the initial build; there is no session to continue.
        phase = PhaseResult("skipped", 0, Usage(), 0.0)
    else:
        message = cr.message()
        _add_user_text(s.messages, message)
        s.record({"type": "change_request", "id": cr.id, "text": message})
        phase = _run_phase(s, cr.budget)
        s.snapshot()
    s.sandbox.copy_out("workspace", out / "workspace")
    (out / "usage.json").write_text(_usage_json(phase, id=cr.id, start_turn=start_turn))
    return phase


def run_bare_build(
    *,
    spec_text: str,
    sandbox: Sandbox,
    llm: LLMClient,
    model: str,
    budget: Budget,
    run_dir: Path,
    snapshot_every: int = 5,
    clarify: Stakeholder | None = None,
    change_request: CRPhase | None = None,
) -> BuildResult:
    """Run one build into ``run_dir``; the caller owns the sandbox's lifetime.

    ``workspace/`` and ``usage.json`` describe the initial build. With a change request,
    ``change_request/`` holds the workspace and usage after it, and snapshot turn numbers
    carry on from the initial build.
    """
    sandbox.write_text("SPEC.md", spec_text)
    system = SYSTEM_TEMPLATE.format(max_turns=budget.max_turns)
    if clarify is not None:
        (run_dir / LOG_NAME).touch()

    with (run_dir / "transcript.jsonl").open("w") as transcript:

        def record(event: dict[str, Any]) -> None:
            transcript.write(json.dumps(event, default=_jsonable) + "\n")

        session = _Session(
            sandbox=sandbox,
            llm=llm,
            model=model,
            system=system,
            tools=[*TOOLS, ask_tool(clarify.max_questions)] if clarify else TOOLS,
            messages=[{"role": "user", "content": FIRST_MESSAGE}],
            record=record,
            run_dir=run_dir,
            snapshot_every=snapshot_every,
            clarify=clarify,
        )
        record({"type": "system", "text": system})
        record({"type": "user", "text": FIRST_MESSAGE})
        phase = _run_phase(session, budget)
        session.snapshot()
        sandbox.copy_out("workspace", run_dir / "workspace")
        tree = sandbox.exec(f"find {shlex.quote(sandbox.path('workspace'))} -type f | sort")
        (run_dir / "final_tree.txt").write_text(tree.output)
        (run_dir / "usage.json").write_text(_usage_json(phase, snapshots=session.snapshots))
        cr_result = (
            _run_change_request(session, change_request, phase.exit_reason)
            if change_request is not None
            else None
        )

    return BuildResult(
        phase.exit_reason, phase.turns, phase.usage, phase.wall_s, session.snapshots, cr_result
    )
