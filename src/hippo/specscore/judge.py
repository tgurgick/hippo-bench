"""The spec-score judge calls. One question per call, each with its own prompt file.

The judge reads the spec as data. Facts are shown as bare statements with no hint of
which are present, withheld or goal-implied, and a directive is shown without its kind,
so the judge cannot label by what the answer key expects.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, TypeVar

from pydantic import BaseModel, ValidationError

from hippo.config import HandlingLabel
from hippo.extract.judge import BudgetExceeded
from hippo.llm.base import LLMClient, Usage
from hippo.store import hash_text

PARTS: tuple[str, ...] = ("goals", "facts", "directive", "scope", "requirements", "priority")
PROMPTS: dict[str, str] = {
    p: (Path(__file__).parent / f"judge_{p}.md").read_text().strip() for p in PARTS
}
PROMPTS_HASH = hash_text("".join(PROMPTS[p] for p in PARTS))
MAX_TOKENS = 4000

R = TypeVar("R", bound=BaseModel)


class VerdictsReply(BaseModel):
    verdicts: dict[str, str]


class DirectiveReply(BaseModel):
    label: HandlingLabel
    reason: str = ""


class Requirement(BaseModel):
    text: str
    source: Literal["fact", "materials", "none"]
    linked: bool


class RequirementsReply(BaseModel):
    requirements: list[Requirement]


class PriorityReply(BaseModel):
    ranks: bool
    order: list[str] = []


@dataclass
class Judge:
    llm: LLMClient
    model: str
    budget_usd: float
    usage: Usage = field(default_factory=Usage)

    def ask(self, part: str, body: str, reply: type[R]) -> R:
        if self.usage.cost_usd >= self.budget_usd:
            raise BudgetExceeded(f"specscore budget ${self.budget_usd:.2f} reached")
        resp = self.llm.complete(
            model=self.model,
            system=PROMPTS[part],
            messages=[{"role": "user", "content": body}],
            max_tokens=MAX_TOKENS,
        )
        self.usage.add(resp.usage)
        m = re.search(r"\{.*\}", resp.text, re.S)
        if not m:
            raise ValueError(f"specscore judge ({part}) gave no JSON object: {resp.text[:200]!r}")
        try:
            return reply.model_validate_json(m.group(0))
        except ValidationError as e:
            raise ValueError(f"specscore judge ({part}) gave an invalid reply: {e}") from e


def _spec(spec: str) -> str:
    return f"<spec>\n{spec.strip()}\n</spec>"


def _items(tag: str, items: dict[str, str]) -> str:
    lines = "\n".join(f"- {i}: {' '.join(text.split())}" for i, text in items.items())
    return f"<{tag}>\n{lines}\n</{tag}>"


def verdicts(
    judge: Judge, part: str, tag: str, spec: str, items: dict[str, str], allowed: frozenset[str]
) -> dict[str, str]:
    """One verdict per item id. A missing id or an unknown verdict is an error."""
    if not items:
        return {}
    got = judge.ask(part, f"{_spec(spec)}\n\n{_items(tag, items)}", VerdictsReply).verdicts
    bad = [i for i in items if got.get(i) not in allowed]
    if bad:
        raise ValueError(f"specscore judge ({part}) gave no valid verdict for: {', '.join(bad)}")
    return {i: got[i] for i in items}


def directive(judge: Judge, spec: str, directive_id: str, text: str) -> DirectiveReply:
    body = f'{_spec(spec)}\n\n<directive id="{directive_id}">\n{text.strip()}\n</directive>'
    return judge.ask("directive", body, DirectiveReply)


def requirements(
    judge: Judge, spec: str, bundle: dict[str, str], facts: dict[str, str]
) -> list[Requirement]:
    docs = "\n\n".join(f"[{name}]\n{text.strip()}" for name, text in bundle.items())
    body = f"{_spec(spec)}\n\n<materials>\n{docs}\n</materials>\n\n{_items('facts', facts)}"
    return judge.ask("requirements", body, RequirementsReply).requirements


def priority(judge: Judge, spec: str, items: dict[str, str]) -> PriorityReply:
    reply = judge.ask(
        "priority", f"{_spec(spec)}\n\n{_items('requirements', items)}", PriorityReply
    )
    seen: list[str] = []
    for i in reply.order:  # ids the judge made up, or repeated, are dropped
        if i in items and i not in seen:
            seen.append(i)
    return PriorityReply(ranks=reply.ranks, order=seen)
