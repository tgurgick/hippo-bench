"""The fidelity judge: is each fact stated in a rendered spec?

Stated facts and withheld (goal-implied) facts are judged in separate calls. Nothing
the judge writes while it can see a withheld fact is trusted as text: only its verdict
and a quote that is verifiably a passage of the spec are kept for feedback.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from pathlib import Path

from pydantic import BaseModel, ValidationError

from hippo.llm.base import LLMClient, Usage
from hippo.store import hash_text
from hippo.tasks import Fact
from hippo.verify.gate import build_report
from hippo.verify.model import FactVerdict, FidelityReport, Verdict

JUDGE_PROMPT = (Path(__file__).parent / "judge.md").read_text().strip()
JUDGE_PROMPT_HASH = hash_text(JUDGE_PROMPT)
JUDGE_MAX_TOKENS = 4000
# Facts per call: small enough that every verdict fits in JUDGE_MAX_TOKENS.
BATCH_SIZE = 20
REPLY_ATTEMPTS = 2


class BudgetExceeded(RuntimeError):
    """The fidelity spend cap was reached. ``usage`` is what was spent before stopping."""

    def __init__(self, message: str, usage: Usage) -> None:
        super().__init__(message)
        self.usage = usage


class JudgeReplyError(ValueError):
    """The judge's reply could not be used after the allowed attempts."""


class _Item(BaseModel):
    id: str
    verdict: Verdict
    quote: str = ""
    reason: str = ""


class _Reply(BaseModel):
    verdicts: list[_Item]


def _squash(text: str) -> str:
    return " ".join(text.split())


def judge_message(spec_text: str, facts: Sequence[Fact]) -> str:
    listed = "\n".join(f'<fact id="{f.id}">\n{f.statement}\n</fact>' for f in facts)
    return f"<spec>\n{spec_text.strip()}\n</spec>\n\n<facts>\n{listed}\n</facts>"


def _parse(text: str, facts: Sequence[Fact]) -> list[_Item]:
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise JudgeReplyError(f"judge reply holds no JSON object: {text[:200]!r}")
    try:
        reply = _Reply.model_validate(json.loads(m.group(0)))
    except (json.JSONDecodeError, ValidationError) as e:
        raise JudgeReplyError(f"judge reply is not the expected JSON: {e}") from e
    asked = [f.id for f in facts]
    if sorted(i.id for i in reply.verdicts) != sorted(asked):
        got = [i.id for i in reply.verdicts]
        raise JudgeReplyError(f"judge was asked about {asked} but answered for {got}")
    return reply.verdicts


def _judge_batch(
    spec_text: str, facts: Sequence[Fact], llm: LLMClient, model: str, usage: Usage, cap: float
) -> list[FactVerdict]:
    spec_flat = _squash(spec_text)
    error: JudgeReplyError | None = None
    for _ in range(REPLY_ATTEMPTS):
        if usage.cost_usd >= cap:
            raise BudgetExceeded(f"fidelity spend cap ${cap:.2f} reached while judging", usage)
        resp = llm.complete(
            model=model,
            system=JUDGE_PROMPT,
            messages=[{"role": "user", "content": judge_message(spec_text, facts)}],
            max_tokens=JUDGE_MAX_TOKENS,
        )
        usage.add(resp.usage)
        try:
            items = {i.id: i for i in _parse(resp.text, facts)}
        except JudgeReplyError as e:
            error = e
            continue
        return [
            FactVerdict(
                fact_id=f.id,
                priority=f.priority,
                goal_implied=f.goal_implied,
                verdict=items[f.id].verdict,
                quote=items[f.id].quote,
                reason=items[f.id].reason,
                quote_in_spec=bool(items[f.id].quote.strip())
                and _squash(items[f.id].quote) in spec_flat,
            )
            for f in facts
        ]
    raise JudgeReplyError(f"no usable judge reply in {REPLY_ATTEMPTS} attempts: {error}")


def judge_facts(
    spec_text: str, facts: Sequence[Fact], llm: LLMClient, model: str, usage: Usage, cap: float
) -> list[FactVerdict]:
    """One verdict per fact, in order. Spend is added to ``usage``; ``cap`` is in USD."""
    out: list[FactVerdict] = []
    for start in range(0, len(facts), BATCH_SIZE):
        out += _judge_batch(spec_text, facts[start : start + BATCH_SIZE], llm, model, usage, cap)
    return out


def judge_spec(
    spec_text: str,
    stated: Sequence[Fact],
    withheld: Sequence[Fact],
    llm: LLMClient,
    model: str,
    usage: Usage,
    cap: float,
) -> FidelityReport:
    """Judge a spec against the facts it was rendered from, then apply the gate.

    ``stated`` are the facts the renderer saw. ``withheld`` are the goal-implied facts,
    passed only for the clean-condition leak check; pass an empty sequence to skip it.
    """
    if any(f.goal_implied for f in stated) or not all(f.goal_implied for f in withheld):
        raise ValueError("stated facts must not be goal-implied and withheld facts must be")
    verdicts = judge_facts(spec_text, stated, llm, model, usage, cap)
    verdicts += judge_facts(spec_text, withheld, llm, model, usage, cap)
    return build_report(verdicts)
