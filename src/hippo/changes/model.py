"""A change request: a mid-stream requirement change (SPEC §3.12).

On disk, under a task::

    <task>/changes/<cr_id>/cr.yaml             id, text, changed_fact_ids, removed_test_ids
    <task>/changes/<cr_id>/facts.jsonl         facts the CR adds, or replaces by id
    <task>/changes/<cr_id>/tests/              hidden tests added, or replacing same-named files
    <task>/changes/<cr_id>/reference_overlay/  files laid over reference/ to implement the CR

The builder only ever sees ``text``.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict

from hippo.tasks import Fact


class ChangeRequestMeta(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    text: str
    changed_fact_ids: list[str] = []
    removed_test_ids: list[str] = []


@dataclass(frozen=True)
class ChangeRequest:
    meta: ChangeRequestMeta
    root: Path
    facts: tuple[Fact, ...]

    @property
    def id(self) -> str:
        return self.meta.id

    @property
    def text(self) -> str:
        return self.meta.text

    @property
    def tests_dir(self) -> Path:
        return self.root / "tests"

    @property
    def overlay_dir(self) -> Path:
        return self.root / "reference_overlay"


def load_change_request(root: Path) -> ChangeRequest:
    root = Path(root)
    meta = ChangeRequestMeta.model_validate(yaml.safe_load((root / "cr.yaml").read_text()))
    facts_file = root / "facts.jsonl"
    lines = facts_file.read_text().splitlines() if facts_file.exists() else []
    facts = tuple(Fact.model_validate_json(line) for line in lines if line.strip())
    return ChangeRequest(meta=meta, root=root, facts=facts)


def list_change_requests(task_root: Path) -> list[ChangeRequest]:
    base = Path(task_root) / "changes"
    if not base.is_dir():
        return []
    return [load_change_request(d) for d in sorted(base.iterdir()) if (d / "cr.yaml").exists()]
