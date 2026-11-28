"""Scenario directories on disk, and the approval gate the pipeline reads them through.

Beside the layout in ``manifest.py`` a scenario directory may hold::

    <scenario>/dose.json              authority-dose slots (only for dose scenarios)
    <scenario>/dose/<level>/*.md      the bundle documents that carry [[...]] spans
    <scenario>/validation.json        the last validation report
    <scenario>/approval.json          written by the review gate
    <scenario>/review.md              the bundle beside the manifest, for a person

An approval names the content hash it was given for, so an edit after approval makes the
scenario unapproved again.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from hippo.degrade.manifest import Manifest, load_manifest, read_bundle

APPROVAL = "approval.json"
VALIDATION = "validation.json"
REVIEW = "review.md"
DOSE_SPEC = "dose.json"
DOSE_DIR = "dose"
TESTS_DIR = "tests"
API_CONTRACT = "api_contract.md"
_CONTENT_FILES = ("manifest.json", DOSE_SPEC)
_CONTENT_DIRS = ("bundle", TESTS_DIR, DOSE_DIR)


class ScenarioNotApproved(ValueError):
    pass


@dataclass(frozen=True)
class Scenario:
    id: str
    root: Path
    manifest: Manifest

    def bundle(self, level: str) -> dict[str, str]:
        """What a writer or a ``no_spec`` build sees at one level."""
        return read_bundle(self.root, level)

    @property
    def tests_dir(self) -> Path:
        """Hidden directive and out-of-scope tests. Never shown to a writer or builder."""
        return self.root / TESTS_DIR


def api_contract(interface: str) -> str:
    """``api_contract.md``: the interface verbatim, framed as an existing system."""
    return (
        "# API contract (existing system)\n\n"
        "This is the contract of the system that exists today. Other tools already depend "
        "on it, so whatever the team builds must stay compatible with it.\n\n" + interface
    )


def content_hash(scenario_dir: Path) -> str:
    """Hash of everything an approval covers: manifest, bundles, tests and dose files."""
    root = Path(scenario_dir)
    files = [root / n for n in _CONTENT_FILES if (root / n).is_file()]
    for d in _CONTENT_DIRS:
        files += [p for p in (root / d).rglob("*") if p.is_file() and "__pycache__" not in p.parts]
    h = hashlib.sha256()
    for p in sorted(files):
        h.update(p.relative_to(root).as_posix().encode())
        h.update(p.read_bytes())
    return h.hexdigest()


def approval_problem(scenario_dir: Path) -> str | None:
    """Why a scenario may not be used, or None when its approval is current."""
    root = Path(scenario_dir)
    if not (root / APPROVAL).is_file():
        return "it has not been approved"
    record = json.loads((root / APPROVAL).read_text())
    if record.get("content_hash") != content_hash(root):
        return "it was edited after it was approved"
    return None


def load_approved_scenario(scenario_dir: Path) -> Scenario:
    """Load a scenario for use in an experiment. Refuses one without a current approval."""
    root = Path(scenario_dir)
    if not (root / "manifest.json").is_file():
        raise FileNotFoundError(f"{root} is not a scenario (no manifest.json)")
    problem = approval_problem(root)
    if problem:
        raise ScenarioNotApproved(
            f"scenario {root.name} cannot be used: {problem}. Run 'hippo scenario <task> "
            f"--validate {root.name}', then '--review' and '--approve'."
        )
    manifest = load_manifest(root)
    return Scenario(id=manifest.scenario_id, root=root, manifest=manifest)


def scenario_dirs(scenarios_dir: Path) -> list[Path]:
    root = Path(scenarios_dir)
    if not root.is_dir():
        return []
    return sorted(p for p in root.iterdir() if (p / "manifest.json").is_file())


def list_approved_scenarios(scenarios_dir: Path, task_id: str) -> list[Scenario]:
    """A task's scenarios that hold a current approval, in id order."""
    out: list[Scenario] = []
    for d in scenario_dirs(scenarios_dir):
        if approval_problem(d) is None and load_manifest(d).task == task_id:
            out.append(load_approved_scenario(d))
    return out
