"""Apply a rename map to a whole task directory, and check nothing was missed.

Renamed: goals, facts (statements, examples, evidence, test ids), ``interface.md``, the
hidden tests, the reference and any change requests, including file and directory names.
Kept as they are: ids (task, goal, fact, change request), categories, priorities, the
goal-implied flags, and the provenance fields of ``task.yaml`` (id, repo URL, commit,
license), which are harness records that no model is ever shown.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import yaml

from hippo.obfuscate.mapping import ObfuscationMap, rename, words
from hippo.sources.base import TaskMeta, read_meta, write_meta
from hippo.tasks import Fact, Goal

TREES = ("tests", "reference")
CHANGES = "changes"
FACT_TEXT_FIELDS = ("statement", "evidence", "test_ids", "example")
CR_TEXT_FIELDS = ("text", "removed_test_ids")
_PLACEHOLDER = re.compile(r"(\{[a-z_]+\})")


class TransformError(ValueError):
    pass


def _deep(value: Any, renames: dict[str, str]) -> Any:
    """Rename inside every string value. Dict keys are schema, so they stay."""
    if isinstance(value, str):
        return rename(value, renames)
    if isinstance(value, list):
        return [_deep(v, renames) for v in value]
    if isinstance(value, dict):
        return {k: _deep(v, renames) for k, v in value.items()}
    return value


def _files(tree: Path) -> Iterator[Path]:
    for p in sorted(tree.rglob("*")):
        if "__pycache__" in p.parts:
            continue
        if p.is_symlink():
            raise TransformError(f"{p} is a symlink; replace it with a real file to obfuscate")
        if p.is_file():
            yield p


def _read(path: Path) -> str | None:
    try:
        return path.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        return None


def _copy_tree(src: Path, dest: Path, renames: dict[str, str]) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    if not src.is_dir():
        return
    for p in _files(src):
        out = dest.joinpath(*(rename(part, renames) for part in p.relative_to(src).parts))
        if out.exists():
            raise TransformError(f"two files are both renamed to {out.relative_to(dest)}")
        out.parent.mkdir(parents=True, exist_ok=True)
        text = _read(p)
        if text is None:
            out.write_bytes(p.read_bytes())
        else:
            out.write_bytes(rename(text, renames).encode("utf-8"))


def _facts_jsonl(src: Path, renames: dict[str, str]) -> str:
    out = []
    for line in src.read_text().splitlines():
        if line.strip():
            data = Fact.model_validate_json(line).model_dump()
            for field in FACT_TEXT_FIELDS:
                data[field] = _deep(data[field], renames)
            out.append(Fact.model_validate(data).model_dump_json() + "\n")
    return "".join(out)


def _command(cmd: str, renames: dict[str, str]) -> str:
    """Rename a shell command but leave its ``{tests_dir}``-style placeholders intact."""
    parts = _PLACEHOLDER.split(cmd)
    return "".join(p if _PLACEHOLDER.fullmatch(p) else rename(p, renames) for p in parts)


def _meta(meta: TaskMeta, renames: dict[str, str]) -> TaskMeta:
    return meta.model_copy(
        update={
            "test_cmd": _command(meta.test_cmd, renames),
            "entrypoints": [rename(e, renames) for e in meta.entrypoints],
            "hidden_test_paths": [rename(p, renames) for p in meta.hidden_test_paths],
            "whitebox_tests": [rename(p, renames) for p in meta.whitebox_tests],
            # The renamed reference has not run against the renamed tests yet.
            "reference_passes": None,
        }
    )


def _change_request(src: Path, dest: Path, renames: dict[str, str]) -> None:
    dest.mkdir(parents=True)
    cr = yaml.safe_load((src / "cr.yaml").read_text())
    for field in CR_TEXT_FIELDS:
        if field in cr:
            cr[field] = _deep(cr[field], renames)
    (dest / "cr.yaml").write_text(yaml.safe_dump(cr, sort_keys=False))
    if (src / "facts.jsonl").exists():
        (dest / "facts.jsonl").write_text(_facts_jsonl(src / "facts.jsonl", renames))
    for tree in ("tests", "reference_overlay"):
        if (src / tree).is_dir():
            _copy_tree(src / tree, dest / tree, renames)


def transform_task(src: Path, dest: Path, omap: ObfuscationMap) -> None:
    """Write the renamed copy of the task at ``src`` into the empty directory ``dest``."""
    renames = omap.renames()
    goals = [Goal.model_validate(g) for g in json.loads((src / "goals.json").read_text())]
    renamed = [
        g.model_copy(update=_deep(g.model_dump(exclude={"id"}), renames)).model_dump()
        for g in goals
    ]
    (dest / "goals.json").write_text(json.dumps(renamed, indent=2) + "\n")
    (dest / "facts.jsonl").write_text(_facts_jsonl(src / "facts.jsonl", renames))
    (dest / "interface.md").write_text(rename((src / "interface.md").read_text(), renames))
    write_meta(dest, _meta(read_meta(src), renames))
    for tree in TREES:
        _copy_tree(src / tree, dest / tree, renames)
    if (src / CHANGES).is_dir():
        for cr in sorted(d for d in (src / CHANGES).iterdir() if (d / "cr.yaml").exists()):
            _change_request(cr, dest / CHANGES / cr.name, renames)


def _places(root: Path) -> Iterator[tuple[str, str]]:
    """Every (where, text) a name could sit in: file contents and the paths themselves."""
    meta = read_meta(root)
    cmds = [meta.test_cmd, *meta.entrypoints, *meta.hidden_test_paths, *meta.whitebox_tests]
    yield "task.yaml", "\n".join(cmds)
    for name in ("goals.json", "facts.jsonl", "interface.md"):
        yield name, (root / name).read_text()
    for tree in (*TREES, CHANGES):
        if not (root / tree).is_dir():
            continue
        for p in _files(root / tree):
            rel = str(p.relative_to(root))
            yield rel, rel
            text = _read(p)
            # A binary file cannot be renamed, but a name inside it must still be seen.
            yield rel, p.read_bytes().decode("latin-1") if text is None else text


def target_clashes(root: Path, omap: ObfuscationMap) -> list[str]:
    """Targets the task already uses: renaming onto one would merge two different names."""
    targets = set(omap.renames().values())
    found: dict[str, str] = {}
    for where, text in _places(root):
        for word in words(text) & targets:
            found.setdefault(word, where)
    return [f"target {w!r} already occurs in the task ({found[w]})" for w in sorted(found)]


def leftovers(root: Path, omap: ObfuscationMap) -> list[str]:
    """Words in the transformed task that still contain an original name.

    The exact names are gone by construction, so what this finds are inflections the map
    forgot (``orders``, ``exporting``), names inside binary files, and so on. Each needs
    its own map entry, or a place on the map's ``allow`` list if it is a coincidence.
    """
    sources = set(omap.renames())
    allowed = {a.lower() for a in omap.allow}
    found: dict[str, str] = {}
    for where, text in _places(root):
        for word in words(text) - allowed:
            if any(s in word for s in sources):
                found.setdefault(word, where)
    return [f"{w!r} survives in {found[w]}" for w in sorted(found)]
