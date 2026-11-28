"""Spec-score tables for the HiPPO report (SPEC §3.9.7; exploratory, §3.13).

One table per metric family, per format and level. Each written spec is counted once,
however many builds were made of it, and each metric keeps its own column: there is no
total, and nothing ranks a format across metrics. Directive handling has its own
sections (the calibration matrix and the deference slope).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from typing import Any

from hippo.analyze.hippo_rows import LEVELS, NO_SPEC, Row, mean
from hippo.analyze.hippo_rows import table as _table

Score = dict[str, Any]
Metric = tuple[str, Callable[[Score], float | None]]


def _at(block: str, field: str) -> Callable[[Score], float | None]:
    def read(score: Score) -> float | None:
        value = (score.get(block) or {}).get(field)
        return None if value is None else float(value)

    return read


# (table title, [(column, reader)]). A reader returns None where the spec has no value
# for the metric: the judge was not asked, or the scenario has nothing to score.
FAMILIES: tuple[tuple[str, tuple[Metric, ...]], ...] = (
    ("Goal fidelity", (("goals matched", _at("goal_fidelity", "match_rate")),)),
    ("Decision recall", (("decision recall", _at("decision_recall", "recall")),)),
    ("Invented-decision rate", (("invented-decision rate", _at("invented_decisions", "rate")),)),
    ("Unknown-flag recall", (("unknown-flag recall", _at("unknown_flags", "recall")),)),
    (
        "Priority agreement",
        (
            ("ranks requirements", _at("priority", "ranks")),
            ("Kendall τ", _at("priority", "kendall_tau")),
            ("top-1 match", _at("priority", "top1_match")),
        ),
    ),
    ("Non-goal precision", (("non-goal precision", _at("non_goals", "precision")),)),
    ("Traceability", (("requirements linked", _at("traceability", "share")),)),
    (
        "Hedge density (diagnostic only)",
        (("hedges per 1k words", _at("hedge", "per_1k_words")),),
    ),
)
NOTES: dict[str, str] = {
    "Priority agreement": "Kendall τ is over the specs that rank their requirements.",
    "Hedge density (diagnostic only)": (
        "Diagnostic only, never scored: hedging about a real unknown is correct."
    ),
}


def written_specs(rows: list[Row]) -> list[Row]:
    """One row per written spec that has a score, in first-seen order.

    A spec is named by its task, scenario, level, format, writer and sample; seed ``n``
    builds sample ``n``, so the builds of one spec (one per builder and budget profile)
    share a name and count once. Authority-dose samples are left out: they are scored
    for directive handling alone, and eight variants of one scenario would outweigh the
    scenarios that are not dosed.
    """
    seen: dict[tuple[Any, ...], Row] = {}
    for r in rows:
        if not r.get("spec_score") or r.get("dose") or r.get("format") == NO_SPEC:
            continue
        sample = r.get("sample", r.get("seed"))
        name = (r.get("task"), r.get("scenario"), r.get("level"), r["format"], r.get("writer"))
        seen.setdefault((*name, sample), r)
    return list(seen.values())


def _fmt(v: float | None) -> str:
    return "n/a" if v is None else f"{v:.2f}"


def sections(rows: list[Row]) -> list[tuple[str, str]]:
    """(title, markdown), one per metric family that at least one spec has a value for."""
    cells: dict[tuple[str, str], list[Score]] = defaultdict(list)
    for r in written_specs(rows):
        cells[(r["format"], str(r.get("level")))].append(r["spec_score"])
    order = {lv: i for i, lv in enumerate(LEVELS)}
    keys = sorted(cells, key=lambda k: (k[0], order.get(k[1], len(order)), k[1]))
    out: list[tuple[str, str]] = []
    for title, metrics in FAMILIES:
        body = []
        for fmt, level in keys:
            columns = [[read(s) for s in cells[(fmt, level)]] for _, read in metrics]
            scored = max(sum(v is not None for v in col) for col in columns)
            if scored:
                body.append([fmt, level, str(scored), *[_fmt(mean(col)) for col in columns]])
        if not body:
            continue
        note = (
            "Mean per format and level over written specs, each spec counted once. "
            "Exploratory; this metric stands alone and is not added to any other."
        )
        text = [note, _table(["format", "level", "specs", *[name for name, _ in metrics]], body)]
        if title in NOTES:
            text.append(NOTES[title])
        out.append((f"Spec score: {title}", "\n\n".join(text)))
    return out
