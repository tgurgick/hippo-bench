"""The stakeholder a builder may question in clarify mode.

It runs on the host. It is built only from ``Task.spec_inputs()``, so it cannot hold a
goal-implied fact: a builder that asks about one gets "I don't know", the same as it
would for anything else the stated facts do not cover.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

from hippo.grade.schema import ClarifyRow
from hippo.llm.base import LLMClient, Usage
from hippo.store import hash_text
from hippo.tasks import SpecInputs, Task

SYSTEM_PROMPT = (Path(__file__).parent / "system.md").read_text().strip()
STAKEHOLDER_HASH = hash_text(SYSTEM_PROMPT)
ASK_TOOL_NAME = "ask_stakeholder"
LOG_NAME = "clarify.jsonl"
QUESTION_LIMIT = 2000
LIMIT_REPLY = "The question limit has been reached. No further questions will be answered."
FAILED_REPLY = "The stakeholder could not answer that question."


class _Reply(BaseModel):
    model_config = ConfigDict(extra="ignore")
    answer: str
    fact_ids: list[str] = []


@dataclass
class QA:
    """One line of the Q&A log."""

    n: int
    turn: int
    question: str
    answer: str
    fact_ids: list[str]
    refused: bool = False
    cost_usd: float = 0.0


@dataclass
class Stakeholder:
    system: str
    fact_ids: frozenset[str]
    llm: LLMClient
    model: str
    max_questions: int
    asked: int = 0
    usage: Usage = field(default_factory=Usage)

    def ask(self, question: str, turn: int) -> QA:
        """Answer one question. Past ``max_questions`` the reply is a fixed refusal."""
        question = question[:QUESTION_LIMIT]
        if self.asked >= self.max_questions:
            return QA(self.asked + 1, turn, question, LIMIT_REPLY, [], refused=True)
        self.asked += 1
        resp = self.llm.complete(
            model=self.model,
            system=self.system,
            messages=[{"role": "user", "content": question}],
            max_tokens=1000,
        )
        self.usage.add(resp.usage)
        try:
            reply = _parse(resp.text)
        except (ValueError, ValidationError):
            # A malformed reply still used up a question; the builder gets no facts.
            return QA(self.asked, turn, question, FAILED_REPLY, [], cost_usd=resp.usage.cost_usd)
        revealed = sorted(set(reply.fact_ids) & self.fact_ids)
        return QA(self.asked, turn, question, reply.answer, revealed, cost_usd=resp.usage.cost_usd)


def _parse(text: str) -> _Reply:
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError("stakeholder reply holds no JSON object")
    return _Reply.model_validate(json.loads(m.group(0)))


def stakeholder_system(inputs: SpecInputs) -> str:
    """The stakeholder's whole knowledge. Takes spec inputs, never a task."""
    facts = [
        {"id": f.id, "priority": f.priority, "statement": f.statement}
        | ({"example": f.example} if f.example else {})
        for f in inputs.facts
    ]
    return f"{SYSTEM_PROMPT}\n\n<facts>\n{json.dumps(facts, indent=1)}\n</facts>"


def build_stakeholder(task: Task, llm: LLMClient, model: str, max_questions: int) -> Stakeholder:
    inputs = task.spec_inputs()
    return Stakeholder(
        system=stakeholder_system(inputs),
        fact_ids=frozenset(f.id for f in inputs.facts),
        llm=llm,
        model=model,
        max_questions=max_questions,
    )


def ask_tool(max_questions: int) -> dict[str, Any]:
    """The tool definition a builder gets in clarify mode."""
    return {
        "name": ASK_TOOL_NAME,
        "description": (
            "Ask the project's stakeholder one question about the requirements. "
            f"At most {max_questions} questions are answered."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"question": {"type": "string"}},
            "required": ["question"],
        },
    }


def append_log(run_dir: Path, qa: QA) -> None:
    with (run_dir / LOG_NAME).open("a") as f:
        f.write(json.dumps(asdict(qa)) + "\n")


def clarify_row(run_dir: Path) -> ClarifyRow | None:
    """The clarify numbers for one build, or ``None`` if it ran without clarify mode."""
    log = Path(run_dir) / LOG_NAME
    if not log.exists():
        return None
    entries = [json.loads(line) for line in log.read_text().splitlines() if line.strip()]
    answered = [qa for qa in entries if not qa["refused"]]
    return ClarifyRow(
        questions=len(answered),
        # Builder turns that ended before the turn of the last answered question.
        rounds_before_last_question=answered[-1]["turn"] - 1 if answered else 0,
        facts_revealed=sorted({i for qa in answered for i in qa["fact_ids"]}),
    )
