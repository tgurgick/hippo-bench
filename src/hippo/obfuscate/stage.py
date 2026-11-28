"""The obfuscate stage: transform a task, prove it still works, store it (SPEC §3.3).

An obfuscated task enters the store only if no original name survives in it and its
renamed reference passes its renamed tests in a sandbox. Anything in the store under
this stage is therefore a complete task directory that ``hippo.tasks.load_task`` loads.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

from hippo.obfuscate.mapping import MAP_JSON, MAP_YAML, ObfuscationMap, load_map, validate_map
from hippo.obfuscate.transform import CHANGES, TREES, leftovers, target_clashes, transform_task
from hippo.sandbox.base import Sandbox
from hippo.sources.base import read_meta
from hippo.sources.validate import validate_reference
from hippo.store import Store, hash_dir, hash_text
from hippo.tasks import load_task

STAGE = "obfuscate"


class ObfuscationError(Exception):
    def __init__(self, summary: str, problems: list[str]) -> None:
        super().__init__(summary + ":\n- " + "\n- ".join(problems))
        self.problems = problems


def find_task_root(task: str, tasks_dir: Path) -> Path:
    """A task named on the command line: a task directory, or an id under ``tasks_dir``."""
    for root in (Path(task), Path(tasks_dir) / task):
        if (root / "task.yaml").exists():
            return root
    raise FileNotFoundError(f"no task at {task!r} or {Path(tasks_dir) / task}")


def source_hash(task_root: Path) -> dict[str, str]:
    """Hashes of everything the transformation reads from the source task."""
    root = Path(task_root)
    files = ("task.yaml", "goals.json", "facts.jsonl", "interface.md")
    hashes = {name: hash_text((root / name).read_text()) for name in files}
    for tree in (*TREES, CHANGES):
        if (root / tree).is_dir():
            hashes[tree] = hash_dir(root / tree)
    return hashes


def obfuscate_key(store: Store, task_root: Path, omap: ObfuscationMap) -> str:
    return store.key(STAGE, source_hash(task_root), {"map": omap.model_dump()})


def obfuscate_task(
    task_root: Path,
    omap: ObfuscationMap,
    store: Store,
    sandbox_factory: Callable[[], Sandbox],
    *,
    echo: Callable[[str], None] = print,
) -> Path:
    """Build, validate and store the obfuscated task; return its directory.

    Resumable: a stored result for the same source and map is returned without a sandbox.
    Raises ``ObfuscationError`` (and stores nothing) if the map is unsafe, an original name
    survives, or the renamed reference fails any renamed test.
    """
    task_root = Path(task_root)
    key = obfuscate_key(store, task_root, omap)
    if store.exists(STAGE, key):
        echo(f"obfuscate: reusing {STAGE}/{key[:16]}")
        return store.get(STAGE, key)
    task_id = read_meta(task_root).id
    problems = validate_map(omap) or target_clashes(task_root, omap)
    if problems:
        raise ObfuscationError("the map cannot be applied", problems)
    with store.writer(STAGE, key, {"task": task_id, "source": str(task_root)}) as d:
        transform_task(task_root, d, omap)
        (d / MAP_JSON).write_text(json.dumps(omap.model_dump(), indent=2) + "\n")
        survivors = leftovers(d, omap)
        if survivors:
            raise ObfuscationError(
                f"original names survive; add each to {MAP_YAML} (or to its 'allow' list)",
                survivors,
            )
        load_task(d)
        sandbox = sandbox_factory()
        try:
            report = validate_reference(d, sandbox)
        finally:
            sandbox.close()
        if not report["ok"]:
            failing = [f"{t}: {o}" for t, o in sorted(report["not_passing"].items())]
            raise ObfuscationError(
                f"the renamed reference passes {report['passed']} of {report['tests']} renamed "
                "tests; a renamed word probably means something to Python or a library",
                failing or ["no tests were collected"],
            )
    store.log(STAGE, event="obfuscated", task=task_id, key=key[:16], tests=report["tests"])
    echo(f"obfuscate: {task_id} -> {STAGE}/{key[:16]} ({report['tests']} tests pass)")
    return store.get(STAGE, key)


def obfuscated_task_dir(task_root: Path, store: Store) -> Path:
    """Where the validated obfuscated version of this task lives. For the pipeline.

    Raises if the task has no map or has not been obfuscated with its current content
    and map; ``hippo obfuscate <task>`` fixes both.
    """
    omap = load_map(task_root)
    if omap is None:
        raise FileNotFoundError(
            f"{Path(task_root) / MAP_YAML} not found; run 'hippo obfuscate' for this task first"
        )
    key = obfuscate_key(store, Path(task_root), omap)
    if not store.exists(STAGE, key):
        raise FileNotFoundError(
            f"{task_root} has no validated obfuscated version for its current content and "
            "map; run 'hippo obfuscate' for this task first"
        )
    return store.get(STAGE, key)
