"""The rubric judge for facts no test can check (SPEC §3.7 item 3).

One call per build: the judge reads the non-testable facts and a bounded digest of the
built code and returns a verdict per fact. It only grades. Its input and output stay in
the grade artifact and are never an input to a render, write or build stage, so the
goal-implied facts it may be shown cannot reach a spec. Goal-implied verdicts are
tallied apart from the stated ones, and no rubric number is ever mixed with a test rate.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from hippo.extract.judge import BudgetExceeded, _json_reply
from hippo.grade.hygiene import read_text_file, workspace_files
from hippo.grade.schema import RubricRow
from hippo.llm.base import LLMClient, Usage, cost_usd
from hippo.store import hash_text
from hippo.tasks import Fact, Task

PROMPT = (Path(__file__).parent / "rubric.md").read_text().strip()
PROMPT_HASH = hash_text(PROMPT)
MAX_FILE_CHARS = 12_000
MAX_DIGEST_CHARS = 150_000
MAX_TOKENS = 4000
VERDICTS = ("met", "partially_met", "not_met")
_TALLY_FIELD = {"met": "met", "partially_met": "partial", "not_met": "not_met"}


def rubric_facts(task: Task) -> list[Fact]:
    """The facts the judge grades: every fact marked not testable."""
    return [f for f in task.facts if not f.testable]


def code_digest(
    workspace_dir: Path,
    max_file_chars: int = MAX_FILE_CHARS,
    max_total_chars: int = MAX_DIGEST_CHARS,
) -> str:
    """File tree plus file contents, bounded. Binaries, vendored directories and
    symlinks are left out; a file past the per-file cap is clipped, and files past the
    total cap are listed in the tree but not shown."""
    files = workspace_files(workspace_dir)
    parts = ["<tree>", *(str(f) for f in files), "</tree>"]
    used = sum(len(p) + 1 for p in parts)
    for rel in files:
        text = read_text_file(workspace_dir / rel, limit=max_file_chars * 4)
        if text is None:
            continue
        clipped = len(text) > max_file_chars
        body = text[:max_file_chars] + ("\n[clipped]" if clipped else "")
        block = f'<file path="{rel}">\n{body}\n</file>'
        if used + len(block) > max_total_chars:
            parts.append("[digest size cap reached; remaining files not shown]")
            break
        parts.append(block)
        used += len(block) + 1
    return "\n".join(parts)


def rubric_prompt(facts: list[Fact], digest: str) -> str:
    listed = "\n".join(
        f'<requirement id="{f.id}" category="{f.category}">\n{f.statement}\n</requirement>'
        for f in facts
    )
    return f"<requirements>\n{listed}\n</requirements>\n\n<build>\n{digest}\n</build>"


def worst_case_usd(provider: str, model: str, prompt_chars: int) -> float:
    """Upper bound for one judge call: three characters per input token, full output."""
    return cost_usd(provider, model, prompt_chars // 3 + 1, MAX_TOKENS)


def ask_json(
    llm: LLMClient, model: str, system: str, user: str, budget_usd: float
) -> tuple[dict[str, Any] | None, Usage]:
    """One judge call. Returns ``(None, usage)`` when the reply is not a JSON object, so
    the spend is still reported."""
    if budget_usd <= 0:
        raise BudgetExceeded("no grading budget left for a judge call")
    resp = llm.complete(
        model=model,
        system=system,
        messages=[{"role": "user", "content": user}],
        max_tokens=MAX_TOKENS,
    )
    try:
        reply = _json_reply(resp.text)
    except ValueError:
        return None, resp.usage
    return (reply if isinstance(reply, dict) else None), resp.usage


def _parse_verdicts(reply: dict[str, Any] | None, wanted: set[str]) -> dict[str, tuple[str, str]]:
    out: dict[str, tuple[str, str]] = {}
    items = reply.get("verdicts") if reply else None
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        fact_id, verdict = item.get("id"), item.get("verdict")
        if fact_id in wanted and verdict in VERDICTS and fact_id not in out:
            out[fact_id] = (verdict, str(item.get("evidence", ""))[:500])
    return out


def _tally(facts: list[Fact], verdicts: dict[str, tuple[str, str]]) -> dict[str, int]:
    counts = {"met": 0, "partial": 0, "not_met": 0}
    for f in facts:
        if f.id in verdicts:
            counts[_TALLY_FIELD[verdicts[f.id][0]]] += 1
    return counts


def judge_rubric(
    task: Task, workspace_dir: Path, llm: LLMClient, model: str, *, budget_usd: float
) -> tuple[RubricRow, Usage]:
    """Grade a build's non-testable facts. Returns the row and what the call cost.

    ``met``/``partial``/``not_met`` and ``verdicts`` cover stated facts only;
    goal-implied facts sit in ``goal_implied`` and ``goal_implied_verdicts``. A fact the
    judge gave no valid verdict for is listed in ``unjudged`` and counted nowhere.
    Raises ``BudgetExceeded`` when ``budget_usd`` is already spent.
    """
    facts = rubric_facts(task)
    if not facts:
        return RubricRow(), Usage()
    reply, usage = ask_json(
        llm, model, PROMPT, rubric_prompt(facts, code_digest(workspace_dir)), budget_usd
    )
    verdicts = _parse_verdicts(reply, {f.id for f in facts})
    stated = [f for f in facts if not f.goal_implied]
    implied = [f for f in facts if f.goal_implied]
    row = RubricRow(
        **_tally(stated, verdicts),
        verdicts={f.id: verdicts[f.id][0] for f in stated if f.id in verdicts},
        goal_implied=_tally(implied, verdicts),
        goal_implied_verdicts={f.id: verdicts[f.id][0] for f in implied if f.id in verdicts},
        evidence={fid: ev for fid, (_, ev) in sorted(verdicts.items())},
        unjudged=sorted(f.id for f in facts if f.id not in verdicts),
    )
    return row, usage
