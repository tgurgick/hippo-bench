"""Churn from a run's snapshot repo (SPEC §3.7 item 8), plus the snapshot listing.

Everything here is git plumbing over text on the host: no file from a snapshot is
executed, and no diff driver or textconv filter is allowed to run.

Churn counts code lines only (``hygiene.is_code_path``), blank lines included, with
rename detection on so that moving a file is not rework. Every line in a snapshot was
added by some earlier diff, so a line deleted by a later diff is by construction a
line "added in one snapshot and deleted or rewritten in a later one".
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from hippo.grade.hygiene import is_code_path
from hippo.grade.schema import ChurnRow

SNAPSHOT_ROOT = "workspace"  # the builder's workspace sits under this directory in each commit
_TURN = re.compile(r"^turn (\d+)$")


@dataclass(frozen=True)
class Snapshot:
    turn: int
    commit: str
    tree: str


def snapshot_repo(run_dir: Path) -> Path:
    return Path(run_dir) / "snapshots"


def git(repo: Path, *args: str, stdin: bytes = b"") -> bytes:
    """Run a read-only git command in ``repo`` and return its stdout."""
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        input=stdin,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"git {' '.join(args[:2])} failed in {repo}: {proc.stderr.decode(errors='replace')}"
        )
    return proc.stdout


def list_snapshots(repo: Path) -> list[Snapshot]:
    """Snapshot commits in turn order. When two commits share a turn (the periodic
    snapshot and the final one), the later commit wins."""
    if not (repo / ".git").exists():
        return []
    by_turn: dict[int, Snapshot] = {}
    log = git(repo, "log", "--reverse", "--format=%H%x09%T%x09%s").decode()
    for line in log.splitlines():
        commit, tree, subject = line.split("\t", 2)
        m = _TURN.match(subject)
        if m:
            by_turn[int(m.group(1))] = Snapshot(int(m.group(1)), commit, tree)
    return [by_turn[t] for t in sorted(by_turn)]


def _empty_tree(repo: Path) -> str:
    return git(repo, "hash-object", "-t", "tree", "--stdin").decode().strip()


def _numstat(repo: Path, old: str, new: str, *, renames: bool) -> list[tuple[int, int, str]]:
    """(added, deleted, path) per text file changed between two trees."""
    out = git(
        repo,
        "diff",
        "--numstat",
        "-z",
        "--no-ext-diff",
        "--no-textconv",
        "-M" if renames else "--no-renames",
        old,
        new,
    ).decode(errors="replace")
    fields = out.split("\0")
    rows: list[tuple[int, int, str]] = []
    i = 0
    while i < len(fields) and fields[i]:
        added, deleted, path = fields[i].split("\t", 2)
        if path:
            i += 1
        else:  # a rename: the old and new paths follow as their own fields
            path = fields[i + 2]
            i += 3
        if added != "-":  # "-" marks a binary file
            rows.append((int(added), int(deleted), path))
    return rows


def _is_code(path: str) -> bool:
    rel = PurePosixPath(path)
    return rel.parts[:1] == (SNAPSHOT_ROOT,) and is_code_path(PurePosixPath(*rel.parts[1:]))


def compute_churn(
    run_dir: Path, *, after_turn: int | None = None, through_turn: int | None = None
) -> ChurnRow:
    """Rework across a run's snapshots: code lines deleted or rewritten after an
    earlier snapshot added them, over code lines in the final snapshot.

    ``through_turn`` stops at that turn (the initial build, when a change request
    followed it). ``after_turn`` counts only later snapshots, against the workspace as
    it stood at that turn (the change-request phase on its own).
    """
    repo = snapshot_repo(run_dir)
    snapshots = [s for s in list_snapshots(repo) if through_turn is None or s.turn <= through_turn]
    baseline = [s for s in snapshots if after_turn is not None and s.turn <= after_turn]
    snapshots = snapshots[len(baseline) :]
    if not snapshots:
        return ChurnRow()
    empty = _empty_tree(repo)
    added = reworked = 0
    previous = baseline[-1].tree if baseline else empty
    for snap in snapshots:
        for plus, minus, path in _numstat(repo, previous, snap.tree, renames=True):
            if _is_code(path):
                added += plus
                reworked += minus
        previous = snap.tree
    final = sum(
        plus
        for plus, _, path in _numstat(repo, empty, snapshots[-1].tree, renames=False)
        if _is_code(path)
    )
    return ChurnRow(
        lines_added=added,
        lines_reworked=reworked,
        final_lines=final,
        ratio=round(reworked / final, 4) if final else None,
    )
