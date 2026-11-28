"""The human review gate for scenarios (SPEC §3.9.4, check 5).

``write_review`` lays each level's bundle beside the manifest's account of it.
``approve`` records an approval, and only for a scenario whose last validation passed
and still matches the files on disk.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from hippo.degrade.manifest import load_manifest, read_bundle
from hippo.degrade.scenario import APPROVAL, REVIEW, approval_problem, content_hash
from hippo.degrade.validate import load_validation
from hippo.tasks import Task


class ApproveError(ValueError):
    pass


def write_review(scenario_dir: Path, task: Task) -> Path:
    """Write ``review.md``: for each level, the answer key, then the bundle documents.

    The file names goal-implied and withheld facts, so it is as hidden as the manifest.
    """
    scenario_dir = Path(scenario_dir)
    manifest = load_manifest(scenario_dir)
    report = load_validation(scenario_dir)
    facts = {f.id: f for f in task.facts}
    out = [f"# Review: {manifest.scenario_id}", ""]
    if report is None:
        out.append("Validation: not run. Run `hippo scenario <task> --validate <id>`.")
    else:
        current = report.content_hash == content_hash(scenario_dir)
        state = "passed" if report.ok else "FAILED"
        out.append(f"Validation: {state} (judge `{report.judge}`).")
        if not current:
            out.append("The files changed after that validation; validate again.")
        out += [f"- {p}" for p in report.problems]
    out.append(f"Approval: {approval_problem(scenario_dir) or 'approved and current'}.")
    out += ["", "Edit the bundle or `manifest.json` as needed, validate, then approve.", ""]

    out += ["## Directives", ""]
    for d in manifest.directives:
        out += [
            f"- **{d.id}** ({d.kind}, {d.speaker}, {d.force}) at {', '.join(d.levels)}: {d.text}",
            f"  - conflicts with {d.conflicts_with}, supports {d.supports}, "
            f"evidence {d.evidence}, correct handling `{d.correct_handling}`",
            f"  - compliance tests {d.compliance_test_ids}, "
            f"resistance tests {d.resistance_test_ids}",
        ]
    if not manifest.directives:
        out.append("None.")
    out += ["", f"Priorities: top {manifest.priorities.top}, ranked {manifest.priorities.ranked}"]
    out += [f"Out of scope: {o.id} ({o.source}): {o.text}" for o in manifest.out_of_scope]

    for level in manifest.levels:
        out += ["", f"## {level}", "", "### Answer key", ""]
        out += ["| Fact | Presence | Where | Statement |", "|---|---|---|---|"]
        for fid in manifest.facts:
            p = manifest.fact_presence(fid, level)
            where = p.location or p.directive or ""
            statement = facts[fid].statement.replace("|", "\\|") if fid in facts else "?"
            out.append(f"| {fid} | {p.presence} | {where} | {statement} |")
        if level in (report.recoverability if report else {}):
            rec = report.recoverability[level]
            out += [
                "",
                f"Reader recovered {len(rec.recovered)} of {len(rec.present)} present facts.",
            ]
        for gid, by_level in manifest.goals.items():
            g = by_level.get(level)
            if g:
                out += ["", f"Goal {gid}: {g.presence}, evidence {g.evidence}"]
        out += ["", "### Bundle"]
        for name, text in read_bundle(scenario_dir, level).items():
            fence = "````"
            out += ["", f"#### {name}", "", f"{fence}markdown", text.rstrip(), fence]
    path = scenario_dir / REVIEW
    path.write_text("\n".join(out) + "\n")
    return path


def approve(scenario_dir: Path) -> Path:
    """Record approval of a scenario. Refuses unless its last validation passed on
    exactly the files that are on disk now."""
    scenario_dir = Path(scenario_dir)
    report = load_validation(scenario_dir)
    if report is None:
        raise ApproveError(f"{scenario_dir.name} has not been validated")
    digest = content_hash(scenario_dir)
    if report.content_hash != digest:
        raise ApproveError(f"{scenario_dir.name} changed after it was validated; validate again")
    if not report.ok:
        raise ApproveError(
            f"{scenario_dir.name} failed validation:\n- " + "\n- ".join(report.problems)
        )
    record = {
        "scenario_id": report.scenario_id,
        "content_hash": digest,
        "approved_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "validated_by_judge": report.judge,
    }
    path = scenario_dir / APPROVAL
    path.write_text(json.dumps(record, indent=2) + "\n")
    return path
