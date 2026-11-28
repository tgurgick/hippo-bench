"""The human review gate as an editable markdown file (``facts_review.md``)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from hippo.extract.agent import DraftFact
from hippo.extract.checks import CheckReport
from hippo.tasks import Goal

KEY_RE = re.compile(r"<!-- hippo-extract: ([0-9a-f]+) -->")
CONFIRM = "interface-checked"
GOAL_COLS = ["id", "statement", "success_metric", "rationale"]
FACT_COLS = [
    "action", "id", "category", "priority", "statement", "goal_ids", "test_ids",
    "candidate", "r1", "r2",
]  # fmt: skip

HELP = """\
Edit this file, then run `hippo extract {task_id} --approve`.

- **Edit** any cell in place. Add a fact by adding a row with a new id.
- **Delete** a fact by changing `keep` to `delete` in the `action` column.
- `goal_ids` and `test_ids` are comma-separated. Every hidden test should map to a fact.
- `candidate` marks a goal-implied candidate: a fact a competent engineer would infer
  from the goal alone. Each candidate needs two verdicts, `yes` or `no`, in `r1` and `r2`.
  {r1_note} Only candidates with two `yes` verdicts are withheld from specs.
- A test may map to goal-implied facts or to other facts, never both.
- `interface` facts describe surface syntax only (names, flags, routes, schemas, file
  layouts, exit codes). Move anything about behavior to another category."""


@dataclass
class FactRow:
    action: str
    id: str
    category: str
    priority: str
    statement: str
    goal_ids: list[str]
    test_ids: list[str]
    candidate: bool
    r1: str
    r2: str


@dataclass
class ReviewTable:
    key: str
    goals: list[Goal]
    rows: list[FactRow]
    interface_checked: bool


def _esc(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", "<br>")


def _unesc(text: str) -> str:
    return text.replace("<br>", "\n").replace("\\|", "|").strip()


def _row(cells: list[str]) -> str:
    return "| " + " | ".join(_esc(c) for c in cells) + " |"


def _table(cols: list[str], rows: list[list[str]]) -> str:
    head = [_row(cols), "|" + "---|" * len(cols)]
    return "\n".join(head + [_row(r) for r in rows])


def _yn(v: bool | None) -> str:
    return "" if v is None else ("yes" if v else "no")


def render_review(
    *,
    task_id: str,
    key: str,
    goals: list[Goal],
    facts: list[DraftFact],
    report: CheckReport,
    exit_reason: str,
    judge_implied: dict[str, dict[str, Any]] | None,
    judge_interface: dict[str, dict[str, Any]] | None,
) -> str:
    r1_note = (
        "`r1` was filled in by the judge model; do not change it. You fill in `r2`."
        if judge_implied is not None
        else "No judge model ran, so two people fill in `r1` and `r2` independently."
    )
    out = [f"<!-- hippo-extract: {key} -->", f"# Fact review: {task_id}", ""]
    out += [HELP.format(task_id=task_id, r1_note=r1_note), "", "## Checks", ""]
    if exit_reason != "done":
        out.append(f"- **The extractor did not finish cleanly** (`{exit_reason}`).")
    out += [f"- **Problem:** {p}" for p in report.problems]
    out += [f"- Note: {w}" for w in report.warnings]
    out.append(f"- Tests mapped to a fact: {report.tests_mapped} of {report.tests_total}.")
    out += [f"- Unmapped test: `{t}`" for t in report.unmapped_tests]
    for fid, v in (judge_interface or {}).items():
        if v["verdict"] == "behavior":
            out.append(f"- **Problem:** the judge reads {fid} as behavior: {v['reason']}")
    out += ["", "## Confirmations", ""]
    out.append(
        f"- [ ] {CONFIRM}: I checked that every `interface` fact describes surface syntax "
        "only. (Needed when no judge ran, or when you edit or add an interface fact.)"
    )
    out += ["", "## Goals", ""]
    out.append(
        _table(GOAL_COLS, [[g.id, g.statement, g.success_metric, g.rationale] for g in goals])
    )
    rows = []
    for f in facts:
        verdict = (judge_implied or {}).get(f.id)
        rows.append(
            [
                "keep",
                f.id,
                f.category,
                f.priority,
                f.statement,
                ", ".join(f.goal_ids),
                ", ".join(f.test_ids),
                "yes" if f.goal_implied_candidate else "",
                _yn(verdict["agree"]) if verdict and f.goal_implied_candidate else "",
                "",
            ]  # fmt: skip
        )
    out += ["", "## Facts", "", _table(FACT_COLS, rows), ""]
    return "\n".join(out)


def _cells(line: str) -> list[str]:
    parts = re.split(r"(?<!\\)\|", line.strip())
    return [_unesc(p) for p in parts[1:-1]]


def _section_rows(text: str, title: str, cols: list[str]) -> list[dict[str, str]]:
    m = re.search(rf"^## {title}\s*$(.*?)(?=^## |\Z)", text, re.M | re.S)
    if not m:
        raise ValueError(f"the review file has no '## {title}' section")
    lines = [ln for ln in m.group(1).splitlines() if ln.strip().startswith("|")]
    if len(lines) < 2 or _cells(lines[0]) != cols:
        raise ValueError(f"the {title} table must keep its header row: {' | '.join(cols)}")
    rows = []
    for n, line in enumerate(lines[2:], 1):
        cells = _cells(line)
        if len(cells) != len(cols):
            raise ValueError(
                f"{title} row {n} has {len(cells)} cells, expected {len(cols)} "
                "(write a literal pipe as \\|)"
            )
        rows.append(dict(zip(cols, cells, strict=True)))
    return rows


def _list(cell: str) -> list[str]:
    return [x.strip().strip("`") for x in cell.split(",") if x.strip()]


def _verdict(cell: str, where: str) -> str:
    v = cell.lower()
    if v not in ("", "yes", "no"):
        raise ValueError(f"{where} must be yes, no or blank, got {cell!r}")
    return v


def parse_review(text: str) -> ReviewTable:
    m = KEY_RE.search(text)
    if not m:
        raise ValueError("the review file has lost its first line (<!-- hippo-extract: ... -->)")
    goals = [Goal.model_validate(r) for r in _section_rows(text, "Goals", GOAL_COLS)]
    rows = []
    for r in _section_rows(text, "Facts", FACT_COLS):
        action = r["action"].lower() or "keep"
        if action not in ("keep", "delete"):
            raise ValueError(f"{r['id']}: action must be keep or delete, got {r['action']!r}")
        rows.append(
            FactRow(
                action=action,
                id=r["id"],
                category=r["category"],
                priority=r["priority"],
                statement=r["statement"],
                goal_ids=_list(r["goal_ids"]),
                test_ids=_list(r["test_ids"]),
                candidate=_verdict(r["candidate"], f"{r['id']} candidate") == "yes",
                r1=_verdict(r["r1"], f"{r['id']} r1"),
                r2=_verdict(r["r2"], f"{r['id']} r2"),
            )
        )
    checked = bool(re.search(rf"^- \[[xX]\] {CONFIRM}", text, re.M))
    return ReviewTable(key=m.group(1), goals=goals, rows=rows, interface_checked=checked)
