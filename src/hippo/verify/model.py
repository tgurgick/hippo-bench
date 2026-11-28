"""The fidelity verdicts and report (SPEC §3.5)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

Verdict = Literal["present", "partially_present", "absent", "contradicted"]
VERDICTS: tuple[Verdict, ...] = ("present", "partially_present", "absent", "contradicted")


class FactVerdict(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fact_id: str
    priority: str
    # True for a withheld fact, which is judged only to detect a leak.
    goal_implied: bool
    verdict: Verdict
    quote: str = ""
    reason: str = ""
    # Whether the quote is a passage of the spec (whitespace aside). Only such quotes
    # are ever passed back to a renderer.
    quote_in_spec: bool = False


class FidelityReport(BaseModel):
    """One judged spec. ``coverage`` is the share of stated facts judged ``present``."""

    model_config = ConfigDict(extra="forbid")
    gate_passed: bool
    failures: list[str]
    coverage: float
    counts: dict[str, int]
    leaks: list[str]
    verdicts: list[FactVerdict]
