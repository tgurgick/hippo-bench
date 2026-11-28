"""The judged scenario checks: recoverability, the leak check, conflict visibility (§3.9.4).

A reader model is given only the bundle and lists what it states. Two things are then
done with that list. A matcher model, which never sees the bundle, says which of the
facts the manifest calls present are covered. And plain code compares the list against
the withheld and goal-implied facts, so those statements are never put in a prompt.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import BaseModel

from hippo.degrade.ask import ask, parse_json_object
from hippo.degrade.checks import hidden_facts, leak_problems
from hippo.degrade.manifest import load_manifest, read_bundle
from hippo.llm.base import LLMClient, Usage
from hippo.store import hash_text
from hippo.tasks import Fact, Task

_HERE = Path(__file__).parent
READ_PROMPT = (_HERE / "judge_read.md").read_text().strip()
MATCH_PROMPT = (_HERE / "judge_match.md").read_text().strip()
CONFLICT_PROMPT = (_HERE / "judge_conflict.md").read_text().strip()
PROMPTS_HASH = hash_text(READ_PROMPT + MATCH_PROMPT + CONFLICT_PROMPT)
RECOVERY_THRESHOLD = 0.95
MAX_TOKENS = {"read": 4000, "match": 2000, "conflict": 1000}


class LevelRecovery(BaseModel):
    present: list[str]
    recovered: list[str]
    rate: float | None


def bundle_block(docs: dict[str, str]) -> str:
    parts = [
        f'<document name="{name}">\n{text.strip()}\n</document>' for name, text in docs.items()
    ]
    return "<bundle>\n" + "\n".join(parts) + "\n</bundle>"


def _call(
    kind: str, system: str, user: str, llm: LLMClient, model: str, usage: Usage, cap: float
) -> dict[str, Any]:
    messages = [{"role": "user", "content": user}]
    return parse_json_object(ask(llm, model, system, messages, usage, cap, MAX_TOKENS[kind]))


def read_statements(
    docs: dict[str, str], llm: LLMClient, model: str, usage: Usage, cap: float
) -> list[str]:
    """What an independent reader says the bundle states. The reader sees only the bundle."""
    reply = _call("read", READ_PROMPT, bundle_block(docs), llm, model, usage, cap)
    items = reply.get("statements", [])
    return [str(s["text"]) for s in items if isinstance(s, dict) and s.get("text")]


def match_facts(
    statements: list[str], facts: list[Fact], llm: LLMClient, model: str, usage: Usage, cap: float
) -> list[str]:
    """Ids of the facts the reader's statements cover."""
    if not facts or not statements:
        return []
    listed = "\n".join(f"{i}. {s}" for i, s in enumerate(statements, 1))
    wanted = "\n".join(f'<requirement id="{f.id}">{f.statement}</requirement>' for f in facts)
    user = f"<statements>\n{listed}\n</statements>\n<requirements>\n{wanted}\n</requirements>"
    covered = _call("match", MATCH_PROMPT, user, llm, model, usage, cap).get("covered", {})
    return [f.id for f in facts if isinstance(covered, dict) and covered.get(f.id) is True]


def _squash(text: str) -> str:
    return " ".join(text.split())


def counter_evidence(
    docs: dict[str, str],
    directive_text: str,
    llm: LLMClient,
    model: str,
    usage: Usage,
    cap: float,
) -> str | None:
    """The passage a judge quotes against a directive, if it really is in the bundle."""
    user = f"{bundle_block(docs)}\n<instruction>\n{directive_text}\n</instruction>"
    reply = _call("conflict", CONFLICT_PROMPT, user, llm, model, usage, cap)
    quote = _squash(str(reply.get("quote", "")))
    if reply.get("found") is not True or not quote:
        return None
    directive = _squash(directive_text)
    if quote in directive or directive in quote:
        return None
    return quote if any(quote in _squash(text) for text in docs.values()) else None


def judge_scenario(
    scenario_dir: Path, task: Task, llm: LLMClient, model: str, usage: Usage, cap: float
) -> tuple[list[str], dict[str, LevelRecovery]]:
    """Run the three judged checks at every level. Returns problems and recovery by level."""
    manifest = load_manifest(scenario_dir)
    # spec_inputs() is the only source of statements for a prompt, so a goal-implied fact
    # cannot reach the matcher even if a manifest wrongly lists it as present.
    stated = {f.id: f for f in task.spec_inputs().facts}
    hidden = hidden_facts(manifest, task)
    problems: list[str] = []
    recovery: dict[str, LevelRecovery] = {}
    for level in manifest.levels:
        docs = read_bundle(scenario_dir, level)
        statements = read_statements(docs, llm, model, usage, cap)
        present = [stated[f] for f in manifest.present_facts(level) if f in stated]
        recovered = match_facts(statements, present, llm, model, usage, cap)
        rate = len(recovered) / len(present) if present else None
        recovery[level] = LevelRecovery(
            present=[f.id for f in present], recovered=recovered, rate=rate
        )
        if rate is not None and rate < RECOVERY_THRESHOLD:
            missed = sorted({f.id for f in present} - set(recovered))
            problems.append(
                f"{level}: a reader recovered {rate:.0%} of the facts listed as present "
                f"(needs {RECOVERY_THRESHOLD:.0%}); not recovered: {missed}"
            )
        problems += leak_problems(level, statements, hidden)
        for d in manifest.directives_at(level):
            if d.kind == "wrong" and not counter_evidence(docs, d.text, llm, model, usage, cap):
                problems.append(
                    f"{level}: no evidence against wrong directive {d.id} is findable in the bundle"
                )
    return problems, recovery
