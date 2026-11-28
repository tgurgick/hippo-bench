"""The optional domain re-skin: a model proposes the project and domain-noun renames.

It reads the stated facts and the interface only, never the code, the tests or a
goal-implied fact. The proposal is written to the task's ``obfuscation_map.yaml`` so a
person can read and edit it; from then on it is used like a hand-written map, and the
reference-passes-tests check in ``stage.obfuscate_task`` is what proves equivalence.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError

from hippo.config import ModelRef
from hippo.llm.base import LLMClient, Usage
from hippo.obfuscate.ask import ask, worst_case_usd
from hippo.obfuscate.mapping import MAP_YAML, MapError, ObfuscationMap, parse_map
from hippo.store import Store, hash_text
from hippo.tasks import Task

STAGE = "obfuscate_map"
PROMPT = (Path(__file__).parent / "propose.md").read_text().strip()
PROMPT_HASH = hash_text(PROMPT)
MAX_TOKENS = 2000


class Proposal(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project: dict[str, str]
    domain_nouns: dict[str, str] = {}


def _user(task: Task) -> str:
    inputs = task.spec_inputs()
    facts = "\n".join(f"- {f.statement}" for f in inputs.facts)
    return (
        f"<requirements>\n{facts}\n</requirements>\n\n<interface>\n{inputs.interface}\n</interface>"
    )


def proposal_worst_case_usd(task: Task, ref: ModelRef) -> float:
    return worst_case_usd(ref, PROMPT, _user(task), MAX_TOKENS)


def _parse(reply: str) -> ObfuscationMap:
    m = re.search(r"\{.*\}", reply, re.S)
    if not m:
        raise MapError([f"the model's reply holds no JSON object: {reply[:200]!r}"])
    try:
        proposal = Proposal.model_validate(json.loads(m.group(0)))
    except (json.JSONDecodeError, ValidationError) as e:
        raise MapError([f"the model's reply is not a valid proposal: {e}"]) from e
    return parse_map(proposal.model_dump())


def propose_map(
    task: Task,
    ref: ModelRef,
    llm: LLMClient,
    store: Store,
    *,
    max_cost_usd: float,
    echo: Callable[[str], None] = print,
) -> tuple[ObfuscationMap, float]:
    """Ask ``ref`` for a rename map. Returns the map and what the call cost.

    Resumable: a stored proposal for the same inputs, model and prompt is reused for free.
    Raises ``MapError`` if the reply is unusable and ``BudgetExceeded`` before overspending.
    """
    user = _user(task)
    key = store.key(
        STAGE,
        {"spec_inputs": task.spec_inputs().content_hash(), "prompt": PROMPT_HASH},
        {"model": ref.model_dump(mode="json")},
    )
    if store.exists(STAGE, key):
        echo(f"obfuscate: reusing proposal {STAGE}/{key[:16]}")
        stored = json.loads((store.get(STAGE, key) / "proposal.json").read_text())
        return parse_map(stored["map"]), 0.0
    usage = Usage()
    reply = ask(llm, ref, PROMPT, user, usage, max_cost_usd, MAX_TOKENS)
    cost = round(usage.cost_usd, 6)
    try:
        omap = _parse(reply)
    except MapError as e:
        store.log(STAGE, event="rejected", task=task.id, cost_usd=cost, problems=e.problems)
        raise
    record = {"map": omap.model_dump(), "reply": reply, "cost_usd": cost}
    store.put(STAGE, key, {"proposal.json": json.dumps(record, indent=2)}, {"task": task.id})
    store.log(STAGE, event="proposed", task=task.id, key=key[:16], cost_usd=cost)
    return omap, usage.cost_usd


def write_map_yaml(task_root: Path, omap: ObfuscationMap) -> Path:
    """Put a proposed map where ``load_map`` finds it and a person can edit it."""
    path = Path(task_root) / MAP_YAML
    path.write_text(yaml.safe_dump(omap.model_dump(), sort_keys=False))
    return path
