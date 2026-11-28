"""Trajectory: the hidden tests run against every snapshot (SPEC §3.7 item 7).

Each snapshot is unpacked on the host with ``git archive`` (text handling only; the
code is never run on the host) and graded in its own fresh sandbox. Results are cached
in the store per snapshot tree, so a re-run, or two snapshots with the same content,
grade once.
"""

from __future__ import annotations

import io
import json
import tarfile
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from hippo.grade.churn import SNAPSHOT_ROOT, Snapshot, git, list_snapshots, snapshot_repo
from hippo.grade.grader import fact_scores, grade_workspace
from hippo.grade.schema import TrajectoryPoint, TrajectoryRow
from hippo.sandbox.base import Sandbox
from hippo.store import Store
from hippo.tasks import Task

STAGE = "trajectory"
RESULTS = "results.json"


def extract_snapshot(repo: Path, snap: Snapshot, dest: Path) -> Path:
    """Unpack one snapshot under ``dest`` and return its workspace directory."""
    archive = git(repo, "archive", "--format=tar", snap.tree)
    try:
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            for member in tar:
                try:
                    tar.extract(member, dest, filter="data")
                except tarfile.FilterError:
                    # Built by untrusted code: a link or path that leaves the snapshot
                    # is left out rather than followed.
                    continue
    except tarfile.ReadError:
        pass  # an empty tree archives to an empty stream; the workspace is just empty
    workspace = dest / SNAPSHOT_ROOT
    workspace.mkdir(parents=True, exist_ok=True)
    return workspace


def snapshot_results(
    task: Task,
    repo: Path,
    snap: Snapshot,
    sandbox_factory: Callable[[], Sandbox],
    store: Store,
    env: dict[str, Any],
) -> dict[str, str]:
    """Hidden-test outcomes for one snapshot, from the store when already graded."""
    key = store.key(
        STAGE,
        {"tree": snap.tree, "tests": task.tests_hash(), "facts": task.facts_hash()},
        {"test_cmd": task.test_cmd, "env": env},
    )
    if not store.exists(STAGE, key):
        with tempfile.TemporaryDirectory(prefix="hippo-snap-") as tmp:
            workspace = extract_snapshot(repo, snap, Path(tmp))
            sandbox = sandbox_factory()
            try:
                results = grade_workspace(task, workspace, sandbox)
            finally:
                sandbox.close()
        store.put(STAGE, key, {RESULTS: json.dumps(results, indent=2)}, meta={"task": task.id})
        store.log(STAGE, task=task.id, tree=snap.tree, turn=snap.turn, key=key)
    return json.loads((store.get(STAGE, key) / RESULTS).read_text())


def area_under_curve(points: list[TrajectoryPoint], max_turns: int) -> float | None:
    """Area under must-pass over turns, as a share of the turn budget (0..1).

    The curve is a step function: zero until the first snapshot, then each snapshot's
    rate holds until the next one, and the last holds to the end of the budget (a build
    that stops early keeps what it built). ``None`` when the task has no must facts.
    """
    known = [(min(p.turn, max_turns), p.must_pass_rate) for p in points]
    if max_turns <= 0 or not known or any(rate is None for _, rate in known):
        return None
    area = 0.0
    for (turn, rate), (next_turn, _) in zip(known, [*known[1:], (max_turns, None)], strict=True):
        area += float(rate or 0.0) * (next_turn - turn)
    return round(area / max_turns, 4)


def grade_trajectory(
    task: Task,
    run_dir: Path,
    sandbox_factory: Callable[[], Sandbox],
    store: Store,
    *,
    max_turns: int,
    env: dict[str, Any],
    through_turn: int | None = None,
) -> TrajectoryRow:
    """Must-fact pass rate at every snapshot of one run.

    ``through_turn`` leaves out later snapshots: those of a change-request phase, which
    the original tests do not describe.

    ``max_turns`` is the build's turn budget. ``env`` names what the tests run in (the
    sandbox kind and image) and is part of the cache key. Turn counts are as fine as
    the snapshot interval: ``turns_to_first_must_pass`` is the turn of the first
    snapshot in which at least one stated must fact passes. It is counted per fact,
    not per test, because a test can pass vacuously on an empty workspace.
    """
    repo = snapshot_repo(run_dir)
    points: list[TrajectoryPoint] = []
    first: int | None = None
    for snap in list_snapshots(repo):
        if through_turn is not None and snap.turn > through_turn:
            break
        results = snapshot_results(task, repo, snap, sandbox_factory, store, env)
        rate = fact_scores(task, results)["facts"]["must"]["pass_rate"]
        points.append(TrajectoryPoint(turn=snap.turn, must_pass_rate=rate))
        if first is None and rate:
            first = snap.turn
    return TrajectoryRow(
        points=points,
        turns_to_first_must_pass=first,
        auc=area_under_curve(points, max_turns),
    )
