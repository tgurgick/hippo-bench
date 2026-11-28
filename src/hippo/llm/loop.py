"""The budgeted tool-use loop shared by every host-side agent (builder, extractor).

The loop owns the budget checks, the transcript events and the message bookkeeping.
The caller owns what a tool call does.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any, TextIO

from hippo.config import Budget
from hippo.llm.base import LLMClient, ToolCall, Usage

Record = Callable[[dict[str, Any]], None]


@dataclass
class ToolOutcome:
    """What one tool call returned. ``cost_usd`` is spend the call made on the host."""

    content: str
    is_error: bool = False
    cost_usd: float = 0.0


@dataclass
class LoopResult:
    exit_reason: str  # done | budget_turns | budget_tokens | budget_cost | timeout | error
    turns: int
    usage: Usage
    wall_s: float


def jsonable(obj: Any) -> Any:
    """``json.dumps`` fallback for provider content blocks."""
    return obj.model_dump() if hasattr(obj, "model_dump") else str(obj)


def recorder(transcript: TextIO) -> Record:
    """A function that appends one event to a JSON-lines transcript."""

    def record(event: dict[str, Any]) -> None:
        transcript.write(json.dumps(event, default=jsonable) + "\n")

    return record


def run_tool_loop(
    *,
    llm: LLMClient,
    model: str,
    system: str,
    tools: list[dict[str, Any]],
    messages: list[dict[str, Any]],
    budget: Budget,
    record: Record,
    run_call: Callable[[ToolCall, int], ToolOutcome],
    first_turn: int = 0,
    after_tools: Callable[[int], None] | None = None,
) -> LoopResult:
    """Run the conversation in ``messages`` until the model stops or ``budget`` runs out.

    Turns are numbered from ``first_turn + 1`` in the transcript and in the callbacks.
    ``exit_reason`` is ``error`` only for a refusal. A provider or transport failure
    propagates, so the caller's store writer discards the run and it is retried instead
    of being kept as a finished one.
    """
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
        resp = llm.complete(model=model, system=system, messages=messages, tools=tools)
        turns += 1
        turn = first_turn + turns
        usage.add(resp.usage)
        record(
            {
                "type": "assistant",
                "turn": turn,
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
            outcome = run_call(call, turn)
            usage.cost_usd += outcome.cost_usd
            results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": call.id,
                    "content": outcome.content,
                    "is_error": outcome.is_error,
                }
            )
        record({"type": "tool_results", "turn": turn, "content": results})
        messages.append({"role": "user", "content": results})
        if after_tools is not None:
            after_tools(turn)
    return LoopResult(exit_reason, turns, usage, round(time.monotonic() - start, 2))
