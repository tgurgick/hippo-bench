"""The rename map and the word-level, case-preserving replacement it drives.

Text is cut into words at every non-letter and at camelCase humps, so ``order`` is found
in ``order_store``, ``OrderStore`` and ``ORDER_LIMIT`` but not in ``border`` or
``orders``. A name is one lowercase word; plurals and other inflections are separate
entries, and a compound name (``flask-login``) is mapped word by word.
"""

from __future__ import annotations

import builtins
import keyword
import re
import sys
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict

MAP_YAML = "obfuscation_map.yaml"
MAP_JSON = "obfuscation_map.json"

# A letter straight after a backslash belongs to an escape (``\tpending``), not a word.
WORD = re.compile(r"(?<!\\)(?:[A-Z]+(?![a-z])|[A-Z]?[a-z]+)")
_NAME = re.compile(r"^[a-z]+$")
# Renaming any of these changes what the code means rather than what it is called.
RESERVED: frozenset[str] = frozenset(
    n.lower()
    for n in (*keyword.kwlist, *keyword.softkwlist, *dir(builtins), *sys.stdlib_module_names)
)


class MapError(ValueError):
    def __init__(self, problems: list[str]) -> None:
        super().__init__("obfuscation map rejected:\n- " + "\n- ".join(problems))
        self.problems = problems


class ObfuscationMap(BaseModel):
    """``original word -> replacement``, grouped the way SPEC §3.3 lists them."""

    model_config = ConfigDict(extra="forbid")
    project: dict[str, str] = {}
    packages: dict[str, str] = {}
    commands: dict[str, str] = {}
    domain_nouns: dict[str, str] = {}
    # Words that contain an original name by accident ("border" when "order" is
    # renamed). They are left alone and do not count as a surviving name.
    allow: list[str] = []

    def groups(self) -> dict[str, dict[str, str]]:
        return {
            "project": self.project,
            "packages": self.packages,
            "commands": self.commands,
            "domain_nouns": self.domain_nouns,
        }

    def renames(self) -> dict[str, str]:
        """All groups as one mapping. Only meaningful for a map ``validate_map`` accepts."""
        flat: dict[str, str] = {}
        for group in self.groups().values():
            flat.update(group)
        return flat


def validate_map(omap: ObfuscationMap) -> list[str]:
    """Every reason this map cannot be applied safely. Empty means usable."""
    problems: list[str] = []
    flat: dict[str, str] = {}
    for group, entries in omap.groups().items():
        for src, dst in entries.items():
            for word in (src, dst):
                if not _NAME.match(word):
                    problems.append(f"{group}: {word!r} must be one lowercase word (letters only)")
                elif word in RESERVED:
                    problems.append(
                        f"{group}: {word!r} is a Python keyword, builtin or stdlib module"
                    )
            if src == dst:
                problems.append(f"{group}: {src!r} is renamed to itself")
            if flat.get(src, dst) != dst:
                problems.append(f"{src!r} has two targets: {flat[src]!r} and {dst!r}")
            flat[src] = dst
    if not flat:
        problems.append("the map renames nothing")
    by_target: dict[str, list[str]] = {}
    for src, dst in flat.items():
        by_target.setdefault(dst, []).append(src)
    for dst, sources in sorted(by_target.items()):
        if len(sources) > 1:
            problems.append(f"targets collide: {sorted(sources)} all become {dst!r}")
        inside = sorted(s for s in flat if s in dst and s != dst)
        if inside or dst in flat:
            problems.append(f"target {dst!r} contains the original name(s) {inside or [dst]}")
    return problems


def parse_map(data: object) -> ObfuscationMap:
    """Validate a map read from YAML or from a model's reply. Raises ``MapError``."""
    try:
        omap = ObfuscationMap.model_validate(data)
    except ValueError as e:
        raise MapError([str(e)]) from e
    problems = validate_map(omap)
    if problems:
        raise MapError(problems)
    return omap


def load_map(task_root: Path) -> ObfuscationMap | None:
    """The task's hand-written (or reviewed) map, or None when it has none."""
    path = Path(task_root) / MAP_YAML
    return parse_map(yaml.safe_load(path.read_text())) if path.exists() else None


def words(text: str) -> set[str]:
    """The lowercased words of ``text``, cut the same way ``rename`` cuts them."""
    return {m.group(0).lower() for m in WORD.finditer(text)}


def _match_case(original: str, target: str) -> str:
    if original.islower():
        return target
    if original.isupper() and len(original) > 1:
        return target.upper()
    return target.capitalize()


def rename(text: str, renames: dict[str, str]) -> str:
    """Replace every whole word that has an entry, keeping lower, UPPER or Title case."""

    def sub(m: re.Match[str]) -> str:
        word = m.group(0)
        target = renames.get(word.lower())
        return word if target is None else _match_case(word, target)

    return WORD.sub(sub, text)
