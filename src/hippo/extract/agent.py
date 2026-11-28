"""The extraction agent: read-only tools over a task, plus tools to record the draft.

The loop runs on the host. Nothing from the task is executed.
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from hippo.config import Budget
from hippo.extract.checks import CheckReport, check_extraction
from hippo.extract.tools import READ_TOOLS, ToolError, run_read_tool
from hippo.llm.base import LLMClient, ToolCall, Usage
from hippo.store import hash_text
from hippo.tasks import Fact, Goal

SYSTEM_TEMPLATE = (Path(__file__).parent / "system.md").read_text().strip()
SYSTEM_HASH = hash_text(SYSTEM_TEMPLATE)
TOOL_OUTPUT_LIMIT = 20_000


class DraftFact(Fact):
    """A fact as the extractor proposes it. ``goal_implied`` is only ever set by review."""

    goal_implied_candidate: bool = False

    def to_fact(self, goal_implied: bool = False) -> Fact:
        data = self.model_dump(exclude={"goal_implied_candidate", "goal_implied"})
        return Fact(**data, goal_implied=goal_implied)


@dataclass
class Draft:
    goals: list[Goal] = field(default_factory=list)
    facts: dict[str, DraftFact] = field(default_factory=dict)

    def check(self, test_ids: list[str]) -> CheckReport:
        facts = list(self.facts.values())
        candidates = {f.id for f in facts if f.goal_implied_candidate}
        return check_extraction(self.goals, [f.to_fact() for f in facts], candidates, test_ids)


@dataclass
class ExtractionResult:
    draft: Draft
    report: CheckReport
    exit_reason: str  # done | budget_turns | budget_tokens | budget_cost | timeout | error
    turns: int
    usage: Usage
    wall_s: float


_ARRAY = {"type": "array", "items": {"type": "object"}}
WRITE_TOOLS: list[dict[str, Any]] = [
    {
        "name": "set_goals",
        "description": "Record the task's 1-3 goals, replacing any set before.",
        "input_schema": {"type": "object", "properties": {"goals": _ARRAY}, "required": ["goals"]},
    },
    {
        "name": "add_facts",
        "description": "Add facts. A fact whose id already exists is replaced.",
        "input_schema": {"type": "object", "properties": {"facts": _ARRAY}, "required": ["facts"]},
    },
    {
        "name": "remove_facts",
        "description": "Delete facts by id.",
        "input_schema": {
            "type": "object",
            "properties": {"ids": {"type": "array", "items": {"type": "string"}}},
            "required": ["ids"],
        },
    },
    {
        "name": "finish",
        "description": "Run the checks on the inventory. Returns failures to fix, if any.",
        "input_schema": {"type": "object", "properties": {}},
    },
]
TOOLS = READ_TOOLS + WRITE_TOOLS


def _errors(e: ValidationError) -> str:
    return "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors())


def _apply(draft: Draft, root: Path, test_ids: list[str], call: ToolCall) -> tuple[str, bool, bool]:
    """Run one tool call. Returns (output, is_error, finished_clean)."""
    args = call.input
    try:
        if call.name == "set_goals":
            draft.goals = [Goal.model_validate(g) for g in args["goals"]]
            return f"recorded {len(draft.goals)} goals", False, False
        if call.name == "add_facts":
            bad: list[str] = []
            for raw in args["facts"]:
                try:
                    fact = DraftFact.model_validate(raw)
                    if fact.goal_implied:
                        raise ValueError("set goal_implied_candidate, not goal_implied")
                    draft.facts[fact.id] = fact
                except ValidationError as e:
                    bad.append(f"{raw.get('id', '?')}: {_errors(e)}")
                except ValueError as e:
                    bad.append(f"{raw.get('id', '?')}: {e}")
            msg = f"{len(draft.facts)} facts recorded"
            if bad:
                return msg + "; rejected: " + " | ".join(bad), True, False
            return msg, False, False
        if call.name == "remove_facts":
            for i in args["ids"]:
                draft.facts.pop(str(i), None)
            return f"{len(draft.facts)} facts recorded", False, False
        if call.name == "finish":
            report = draft.check(test_ids)
            if report.ok:
                notes = "".join(f"\n- note: {w}" for w in report.warnings)
                return "all checks pass" + notes, False, True
            return "checks failed:\n- " + "\n- ".join(report.problems), True, False
        return run_read_tool(root, call.name, args), False, False
    except ToolError as e:
        return f"tool error: {e}", True, False
    except ValidationError as e:
        return f"invalid input: {_errors(e)}", True, False
    except (KeyError, TypeError, ValueError) as e:
        return f"invalid input: {type(e).__name__}: {e}", True, False


def first_message(test_ids: list[str]) -> str:
    return (
        "Extract the goals and the fact inventory for the program in reference/.\n\n"
        f"The suite in tests/ has {len(test_ids)} tests. Use exactly these ids in test_ids:\n"
        + "\n".join(test_ids)
    )


def _jsonable(obj: Any) -> Any:
    return obj.model_dump() if hasattr(obj, "model_dump") else str(obj)


def run_extraction(
    *,
    task_root: Path,
    test_ids: list[str],
    llm: LLMClient,
    model: str,
    budget: Budget,
    transcript_path: Path,
) -> ExtractionResult:
    system = SYSTEM_TEMPLATE.format(max_turns=budget.max_turns)
    messages: list[dict[str, Any]] = [{"role": "user", "content": first_message(test_ids)}]
    draft = Draft()
    usage = Usage()
    start = time.monotonic()
    turns = 0
    finished = False
    exit_reason = "budget_turns"
    with transcript_path.open("w") as transcript:

        def record(event: dict[str, Any]) -> None:
            transcript.write(json.dumps(event, default=_jsonable) + "\n")

        record({"type": "system", "text": system})
        record({"type": "user", "text": messages[0]["content"]})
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
            except Exception as e:  # noqa: BLE001 - keep whatever draft exists for review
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
                exit_reason = "done" if finished else "stopped_before_finish"
                break
            results = []
            for call in resp.tool_calls:
                out, is_error, clean = _apply(draft, task_root, test_ids, call)
                if call.name == "finish":
                    finished = clean
                elif call.name in ("set_goals", "add_facts", "remove_facts"):
                    finished = False  # an edit after a clean finish needs a new check
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": call.id,
                        "content": out[:TOOL_OUTPUT_LIMIT],
                        "is_error": is_error,
                    }
                )
            record({"type": "tool_results", "turn": turns, "content": results})
            messages.append({"role": "user", "content": results})
    return ExtractionResult(
        draft, draft.check(test_ids), exit_reason, turns, usage, round(time.monotonic() - start, 2)
    )
