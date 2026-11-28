"""The fidelity gate, the feedback for a re-render, and the human spot-check sample."""

from __future__ import annotations

import math
from collections.abc import Sequence

from hippo.store import hash_text
from hippo.tasks import Fact
from hippo.verify.model import VERDICTS, FactVerdict, FidelityReport

GENERIC_LEAK_FEEDBACK = (
    "The draft states at least one requirement that is not in the skeleton. "
    "Remove everything the skeleton does not contain."
)


def build_report(verdicts: Sequence[FactVerdict]) -> FidelityReport:
    """Apply the gate: every must fact present, nothing contradicted, no leak.

    A withheld (goal-implied) fact must be ``absent``. ``present`` or
    ``partially_present`` is a leak; ``contradicted`` fails like any contradiction.
    """
    failures: list[str] = []
    leaks: list[str] = []
    for v in verdicts:
        if v.goal_implied:
            if v.verdict in ("present", "partially_present"):
                leaks.append(v.fact_id)
                failures.append(f"{v.fact_id}: goal-implied fact is {v.verdict} (leak)")
            elif v.verdict == "contradicted":
                failures.append(f"{v.fact_id}: goal-implied fact is contradicted")
        elif v.verdict == "contradicted":
            failures.append(f"{v.fact_id}: contradicted")
        elif v.priority == "must" and v.verdict != "present":
            failures.append(f"{v.fact_id}: must fact is {v.verdict}")
    stated = [v for v in verdicts if not v.goal_implied]
    present = sum(1 for v in stated if v.verdict == "present")
    return FidelityReport(
        gate_passed=not failures,
        failures=failures,
        coverage=round(present / len(stated), 4) if stated else 0.0,
        counts={name: sum(1 for v in stated if v.verdict == name) for name in VERDICTS},
        leaks=leaks,
        verdicts=list(verdicts),
    )


def build_feedback(report: FidelityReport, stated: Sequence[Fact]) -> str:
    """What the renderer is told to fix. Returns "" when the gate passed.

    A stated fact is named by its statement, which the renderer already holds. A
    withheld fact is never named: the renderer gets only the judge's quote, and only
    when that quote is a passage of the renderer's own draft. The judge's free-text
    reason is used for stated facts alone, whose calls never held a withheld fact.
    """
    statements = {f.id: f.statement for f in stated}
    missing: list[str] = []
    contradicted: list[str] = []
    remove: list[str] = []
    for v in report.verdicts:
        quote = f'"{" ".join(v.quote.split())}"' if v.quote_in_spec else ""
        if v.goal_implied:
            if v.verdict != "absent":
                remove.append(f"- {quote}" if quote else f"- {GENERIC_LEAK_FEEDBACK}")
        elif v.verdict == "contradicted":
            said = f" The draft says: {quote}" if quote else ""
            contradicted.append(f"- {statements[v.fact_id]}{said}")
        elif v.priority == "must" and v.verdict != "present":
            note = f" (Reviewer: {v.reason.strip()})" if v.reason.strip() else ""
            missing.append(f"- {statements[v.fact_id]}{note}")
    parts: list[str] = []
    if missing:
        parts.append(
            "These requirements are missing or incomplete. State each one in full:\n"
            + "\n".join(missing)
        )
    if contradicted:
        parts.append(
            "The draft contradicts these requirements. Make it agree with them:\n"
            + "\n".join(contradicted)
        )
    if remove:
        parts.append(
            "These passages state requirements that are not in the skeleton. Remove them:\n"
            + "\n".join(dict.fromkeys(remove))
        )
    return "\n\n".join(parts)


def spot_check_sample(
    verdicts: Sequence[FactVerdict], fraction: float, seed: str
) -> list[FactVerdict]:
    """A deterministic sample of verdicts for human review.

    Verdicts are ordered by a hash of ``seed`` and the fact id, and the first
    ``ceil(fraction * n)`` are taken, so the same spec always yields the same sample.
    """
    if fraction <= 0 or not verdicts:
        return []
    n = min(len(verdicts), math.ceil(fraction * len(verdicts)))
    ranked = sorted(verdicts, key=lambda v: hash_text(f"{seed}:{v.fact_id}"))
    return ranked[:n]
