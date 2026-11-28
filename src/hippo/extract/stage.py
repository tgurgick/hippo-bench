"""The extract stage: run the agent, open the review gate, approve (SPEC §3.2)."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from hippo.extract import judge
from hippo.extract.agent import SYSTEM_HASH, DraftFact, run_extraction
from hippo.extract.checks import CheckReport, check_extraction
from hippo.extract.config import ExtractConfig
from hippo.extract.table import parse_review, render_review
from hippo.llm.base import LLMClient, get_client
from hippo.sources.base import read_meta, write_meta
from hippo.sources.testscan import collect_tests
from hippo.store import Store, hash_dir, hash_text
from hippo.tasks import Fact, Goal, load_task

STAGE = "extract"
REVIEW_FILE = "facts_review.md"
LLMFactory = Callable[[str], LLMClient]


class ApproveError(Exception):
    def __init__(self, problems: list[str]) -> None:
        super().__init__("\n".join(problems))
        self.problems = problems


@dataclass
class ApproveResult:
    facts: int
    goal_implied: int
    report: CheckReport


def extract_key(store: Store, task_root: Path, cfg: ExtractConfig) -> str:
    return store.key(
        STAGE,
        {
            "reference": hash_dir(task_root / "reference"),
            "tests": hash_dir(task_root / "tests"),
            "prompts": [SYSTEM_HASH, judge.PROMPTS_HASH],
        },
        cfg.model_dump(mode="json"),
    )


def run_extract_stage(
    task_root: Path,
    cfg: ExtractConfig,
    store: Store,
    *,
    llm_factory: LLMFactory = get_client,
    echo: Callable[[str], None] = print,
) -> str:
    """Run the extraction agent and the judge. Resumable: a finished run is reused."""
    task_root = Path(task_root)
    key = extract_key(store, task_root, cfg)
    if store.exists(STAGE, key):
        echo(f"extract: reusing {STAGE}/{key[:16]}")
        return key
    task_id = read_meta(task_root).id
    test_ids = collect_tests(task_root / "tests")
    with store.writer(STAGE, key, {"task": task_id, "config": cfg.model_dump(mode="json")}) as d:
        res = run_extraction(
            task_root=task_root,
            test_ids=test_ids,
            llm=llm_factory(cfg.extractor.provider),
            model=cfg.extractor.model,
            budget=cfg.budget,
            transcript_path=d / "transcript.jsonl",
        )
        facts = list(res.draft.facts.values())
        verdicts: dict[str, Any] | None = None
        judge_error: str | None = None
        if cfg.judge:
            plain = [f.to_fact() for f in facts]
            cands = [f.to_fact() for f in facts if f.goal_implied_candidate]
            jl = llm_factory(cfg.judge.provider)
            try:
                verdicts = {
                    "model": cfg.judge.model_dump(),
                    "implied": judge.review_goal_implied(
                        res.draft.goals, cands, jl, cfg.judge.model, res.usage, cfg.max_cost_usd
                    ),
                    "interface": judge.review_interface(
                        plain, jl, cfg.judge.model, res.usage, cfg.max_cost_usd
                    ),
                }
            except Exception as e:  # noqa: BLE001 - keep the draft; review falls back to people
                judge_error = f"{type(e).__name__}: {e}"
        goals_json = json.dumps([g.model_dump() for g in res.draft.goals], indent=2)
        (d / "draft_goals.json").write_text(goals_json)
        (d / "draft_facts.jsonl").write_text("".join(f.model_dump_json() + "\n" for f in facts))
        (d / "tests_index.json").write_text(json.dumps(test_ids, indent=2))
        (d / "checks.json").write_text(json.dumps(res.report.to_dict(), indent=2))
        (d / "judge.json").write_text(json.dumps(verdicts, indent=2))
        usage = {
            "input_tokens": res.usage.input_tokens,
            "output_tokens": res.usage.output_tokens,
            "cost_usd": round(res.usage.cost_usd, 6),
            "turns": res.turns,
            "wall_s": res.wall_s,
            "exit_reason": res.exit_reason,
            "judge_error": judge_error,
        }
        (d / "usage.json").write_text(json.dumps(usage, indent=2))
    store.log(STAGE, event="extracted", task=task_id, key=key[:16], facts=len(facts), **usage)
    echo(
        f"extract: {len(facts)} facts, {len(res.draft.goals)} goals, "
        f"{res.report.tests_mapped}/{res.report.tests_total} tests mapped, "
        f"exit {res.exit_reason}, ${res.usage.cost_usd:.2f}"
    )
    return key


def _load_draft(d: Path) -> tuple[list[Goal], list[DraftFact], dict[str, Any] | None]:
    goals = [Goal.model_validate(g) for g in json.loads((d / "draft_goals.json").read_text())]
    lines = (d / "draft_facts.jsonl").read_text().splitlines()
    facts = [DraftFact.model_validate_json(ln) for ln in lines if ln.strip()]
    return goals, facts, json.loads((d / "judge.json").read_text())


def write_review(task_root: Path, store: Store, key: str) -> Path:
    """Write ``facts_review.md``. Refuses to overwrite one that is already being edited."""
    task_root = Path(task_root)
    path = task_root / REVIEW_FILE
    if path.exists():
        if f"hippo-extract: {key}" in path.read_text():
            return path
        raise FileExistsError(f"{path} belongs to an older extraction; delete it to start over")
    d = store.get(STAGE, key)
    goals, facts, verdicts = _load_draft(d)
    report = facts_report(goals, facts, json.loads((d / "tests_index.json").read_text()))
    text = render_review(
        task_id=read_meta(task_root).id,
        key=key,
        goals=goals,
        facts=facts,
        report=report,
        exit_reason=json.loads((d / "usage.json").read_text())["exit_reason"],
        judge_implied=verdicts["implied"] if verdicts else None,
        judge_interface=verdicts["interface"] if verdicts else None,
    )
    path.write_text(text)
    return path


def facts_report(goals: list[Goal], facts: list[DraftFact], test_ids: list[str]) -> CheckReport:
    cands = {f.id for f in facts if f.goal_implied_candidate}
    return check_extraction(goals, [f.to_fact() for f in facts], cands, test_ids)


def interface_md(facts: list[Fact]) -> str:
    """The interface contract, generated from the facts tagged ``interface``."""
    lines = [f"- {f.statement}" for f in facts if f.category == "interface"]
    return "### Interface contract\n\n" + "\n".join(lines) + "\n"


def approve(task_root: Path, store: Store) -> ApproveResult:
    """Re-parse the review file, apply both reviewers' verdicts, and publish the inventory.

    Nothing is written unless every check passes.
    """
    task_root = Path(task_root)
    path = task_root / REVIEW_FILE
    if not path.exists():
        raise ApproveError([f"{path} not found; run 'hippo extract --review' first"])
    try:
        table = parse_review(path.read_text())
    except (ValueError, ValidationError) as e:
        raise ApproveError([str(e)]) from e
    if not store.exists(STAGE, table.key):
        raise ApproveError([f"extraction {table.key[:16]} is not in the store"])
    _, draft_facts, verdicts = _load_draft(store.get(STAGE, table.key))
    drafts = {f.id: f for f in draft_facts}
    j_implied = (verdicts or {}).get("implied", {})
    j_interface = (verdicts or {}).get("interface", {})

    problems: list[str] = []
    facts: list[Fact] = []
    review_log: dict[str, Any] = {}
    needs_confirmation = False
    for row in table.rows:
        if row.action == "delete":
            continue
        base = drafts[row.id].to_fact().model_dump() if row.id in drafts else {"id": row.id}
        agreed = False
        if row.candidate:
            stored = j_implied.get(row.id)
            r1 = row.r1
            if stored is not None:
                judged = "yes" if stored["agree"] else "no"
                if r1 not in ("", judged):
                    problems.append(f"{row.id}: r1 is the judge's verdict ({judged}); leave it")
                r1 = judged
            if not r1 or not row.r2:
                problems.append(f"{row.id}: a goal-implied candidate needs yes or no in r1 and r2")
            agreed = r1 == "yes" and row.r2 == "yes"
            review_log[row.id] = {
                "r1": {"by": "judge" if stored is not None else "human", "agree": r1 == "yes"},
                "r1_reason": stored["reason"] if stored is not None else None,
                "r2": {"by": "human", "agree": row.r2 == "yes"},
                "agreed": agreed,
            }
        try:
            fact = Fact.model_validate(
                {
                    **base,
                    "category": row.category,
                    "priority": row.priority,
                    "statement": row.statement,
                    "goal_ids": row.goal_ids,
                    "test_ids": row.test_ids,
                    "testable": bool(row.test_ids),
                    "goal_implied": agreed,
                }
            )
        except ValidationError as e:
            problems.append(f"{row.id}: {'; '.join(x['msg'] for x in e.errors())}")
            continue
        facts.append(fact)
        if fact.category == "interface":
            v = j_interface.get(fact.id)
            if v is None or v["statement_hash"] != hash_text(fact.statement):
                needs_confirmation = True
            elif v["verdict"] == "behavior":
                problems.append(
                    f"{fact.id}: the judge reads this interface fact as behavior "
                    f"({v['reason']}); reword it or move it to another category"
                )
    if needs_confirmation and not table.interface_checked:
        problems.append(
            "tick the interface-checked box: some interface facts have no judge verdict"
        )

    test_ids = collect_tests(task_root / "tests")
    implied = {f.id for f in facts if f.goal_implied}
    report = check_extraction(table.goals, facts, implied, test_ids)
    problems += report.problems
    if problems:
        raise ApproveError(problems)

    goals_json = json.dumps([g.model_dump() for g in table.goals], indent=2) + "\n"
    (task_root / "goals.json").write_text(goals_json)
    lines = (f.model_dump_json(exclude_defaults=True) for f in facts)
    (task_root / "facts.jsonl").write_text("".join(ln + "\n" for ln in lines))
    (task_root / "interface.md").write_text(interface_md(facts))
    (task_root / "coverage_gaps.json").write_text(
        json.dumps({"unmapped_tests": report.unmapped_tests, **report.to_dict()}, indent=2)
    )
    (task_root / "goal_implied_review.json").write_text(json.dumps(review_log, indent=2))
    load_task(task_root)  # the same validation every later stage relies on
    meta = read_meta(task_root)
    meta.facts_approved = True
    write_meta(task_root, meta)
    store.log(STAGE, event="approved", task=meta.id, facts=len(facts), goal_implied=len(implied))
    return ApproveResult(len(facts), len(implied), report)
