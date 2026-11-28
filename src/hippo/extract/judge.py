"""The model reviewer: goal-implied candidates and the interface surface check.

It sees goal and fact statements only, never code, tests or the extractor's reasoning.
Each item is judged in its own call so verdicts stay independent.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, StrictBool

from hippo.llm.base import LLMClient, Usage
from hippo.store import hash_text
from hippo.tasks import Fact, Goal

IMPLIED_PROMPT = (Path(__file__).parent / "judge_implied.md").read_text().strip()
INTERFACE_PROMPT = (Path(__file__).parent / "judge_interface.md").read_text().strip()
PROMPTS_HASH = hash_text(IMPLIED_PROMPT + INTERFACE_PROMPT)


class BudgetExceeded(RuntimeError):
    pass


class ImpliedReply(BaseModel):
    agree: StrictBool
    reason: str = ""


class InterfaceReply(BaseModel):
    verdict: Literal["surface", "behavior"]
    reason: str = ""


def _json_reply(text: str) -> dict[str, Any]:
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError(f"judge reply holds no JSON object: {text[:200]!r}")
    return json.loads(m.group(0))


def _ask(
    llm: LLMClient, model: str, system: str, user: str, usage: Usage, cap: float
) -> dict[str, Any]:
    if usage.cost_usd >= cap:
        raise BudgetExceeded(f"extract spend cap ${cap:.2f} reached during review")
    resp = llm.complete(
        model=model, system=system, messages=[{"role": "user", "content": user}], max_tokens=2000
    )
    usage.add(resp.usage)
    return _json_reply(resp.text)


def review_goal_implied(
    goals: list[Goal], candidates: list[Fact], llm: LLMClient, model: str, usage: Usage, cap: float
) -> dict[str, dict[str, Any]]:
    by_id = {g.id: g for g in goals}
    out: dict[str, dict[str, Any]] = {}
    for f in candidates:
        linked = "\n".join(f"- {by_id[g].statement}" for g in f.goal_ids if g in by_id)
        user = f'Goals:\n{linked}\n\n<fact id="{f.id}">\n{f.statement}\n</fact>'
        reply = ImpliedReply.model_validate(_ask(llm, model, IMPLIED_PROMPT, user, usage, cap))
        out[f.id] = {"agree": reply.agree, "reason": reply.reason}
    return out


def review_interface(
    facts: list[Fact], llm: LLMClient, model: str, usage: Usage, cap: float
) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for f in facts:
        if f.category != "interface":
            continue
        user = f'<fact id="{f.id}">\n{f.statement}\n</fact>'
        reply = InterfaceReply.model_validate(_ask(llm, model, INTERFACE_PROMPT, user, usage, cap))
        out[f.id] = {
            "verdict": reply.verdict,
            "reason": reply.reason,
            "statement_hash": hash_text(f.statement),
        }
    return out
