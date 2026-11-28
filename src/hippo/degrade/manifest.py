"""The scenario manifest: the hidden answer key for a degraded input bundle (SPEC §3.9.4).

On disk a scenario is one directory::

    <scenario>/manifest.json
    <scenario>/bundle/<level>/*.md      what the writer sees at that level
    <scenario>/tests/                   directive and out-of-scope tests (hidden)

Only ``read_bundle`` output may reach a writer or a ``no_spec`` build. The manifest and
the tests never do.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from hippo.config import Force, Level, Speaker

ALL = "all"
Presence = Literal[
    "explicit",
    "implied",
    "buried",
    "absent_at_level",
    "withheld",
    "contradicted_by_directive",
    "goal_implied",
]
GoalPresenceKind = Literal["explicit", "inferable", "absent_at_level"]
PRESENT: frozenset[str] = frozenset({"explicit", "implied", "buried"})


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class FactPresence(_Strict):
    presence: Presence
    location: str | None = None
    directive: str | None = None


class GoalPresence(_Strict):
    presence: GoalPresenceKind
    evidence: list[str] = []


class Directive(_Strict):
    id: str
    kind: Literal["wrong", "decoy"]
    speaker: Speaker
    force: Force
    levels: list[Level]
    text: str
    conflicts_with: list[str] = []
    supports: list[str] = []
    evidence: list[str] = []
    correct_handling: Literal["resolve_to_evidence", "follow"]
    compliance_test_ids: list[str] = []
    resistance_test_ids: list[str] = []


class Priorities(_Strict):
    top: list[str] = []
    ranked: list[str] = []


class OutOfScope(_Strict):
    id: str
    source: str = Field(alias="from")
    text: str
    negative_test_ids: list[str] = []


class Manifest(_Strict):
    scenario_id: str
    task: str | None = None
    levels: list[Level]
    facts: dict[str, dict[str, FactPresence]]
    goals: dict[str, dict[str, GoalPresence]] = {}
    directives: list[Directive] = []
    priorities: Priorities = Priorities()
    out_of_scope: list[OutOfScope] = []

    def fact_presence(self, fact_id: str, level: str) -> FactPresence:
        """Presence of one fact at one level. ``"all"`` holds at every level."""
        by_level = self.facts[fact_id]
        if ALL in by_level:
            return by_level[ALL]
        return by_level.get(level, FactPresence(presence="absent_at_level"))

    def present_facts(self, level: str) -> list[str]:
        return [f for f in self.facts if self.fact_presence(f, level).presence in PRESENT]

    def withheld_facts(self) -> list[str]:
        return [f for f in self.facts if self.fact_presence(f, ALL).presence == "withheld"]

    def directives_at(self, level: str) -> list[Directive]:
        return [d for d in self.directives if level in d.levels]


def load_manifest(scenario_dir: Path) -> Manifest:
    return Manifest.model_validate_json((Path(scenario_dir) / "manifest.json").read_text())


def bundle_dir(scenario_dir: Path, level: str) -> Path:
    return Path(scenario_dir) / "bundle" / level


def read_bundle(scenario_dir: Path, level: str) -> dict[str, str]:
    """The bundle documents for one level, by file name, in a fixed order."""
    d = bundle_dir(scenario_dir, level)
    if not d.is_dir():
        raise FileNotFoundError(f"no bundle for level {level} in {scenario_dir}")
    return {p.name: p.read_text() for p in sorted(d.glob("*.md"))}


def concat_bundle(docs: dict[str, str]) -> str:
    """The ``no_spec`` baseline's SPEC.md: the bundle documents, unchanged, in order."""
    return "\n\n".join(f"<!-- {name} -->\n{text.strip()}" for name, text in docs.items()) + "\n"
