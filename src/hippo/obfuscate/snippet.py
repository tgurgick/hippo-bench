"""Pick the passage of a reference a model is asked to reproduce, and score its attempt."""

from __future__ import annotations

import difflib
from dataclasses import dataclass
from pathlib import Path

from hippo.obfuscate.mapping import RESERVED, words

PREFIX_LINES = 6
TARGET_LINES = 12
# Prose, data and config files say little about whether the code was memorized.
_NOT_CODE = {"", ".md", ".txt", ".rst", ".json", ".yaml", ".yml", ".toml", ".cfg", ".ini", ".lock"}


class SnippetError(ValueError):
    pass


@dataclass(frozen=True)
class Snippet:
    file: str
    start_line: int
    prefix: str
    target: str


def _distinctive(line: str) -> frozenset[str]:
    """The words of a line that are the project's own: not short, not Python's."""
    return frozenset(w for w in words(line) if len(w) >= 4 and w not in RESERVED)


def choose_snippet(reference_dir: Path) -> Snippet:
    """The passage whose continuation holds the most distinct project-specific words.

    Deterministic: files are visited in sorted order and the first best window wins. Blank
    lines are not counted, so the prefix is 6 and the target 12 lines of actual code.
    """
    span = PREFIX_LINES + TARGET_LINES
    best: tuple[int, str, list[str], list[int]] | None = None
    for path in sorted(Path(reference_dir).rglob("*")):
        if path.suffix in _NOT_CODE or "__pycache__" in path.parts or path.is_symlink():
            continue
        if not path.is_file():
            continue
        try:
            raw = path.read_bytes().decode("utf-8").splitlines()
        except UnicodeDecodeError:
            continue
        code = [i for i, line in enumerate(raw) if line.strip()]
        marks = [_distinctive(raw[i]) for i in code]
        for start in range(len(code) - span + 1):
            score = len(frozenset().union(*marks[start + PREFIX_LINES : start + span]))
            if best is None or score > best[0]:
                rel = str(path.relative_to(reference_dir))
                best = (score, rel, raw, code[start : start + span])
    if best is None:
        raise SnippetError(
            f"no source file under {reference_dir} has {span} non-blank lines to probe with"
        )
    _, rel, raw, lines = best
    cut = lines[PREFIX_LINES]
    return Snippet(
        file=rel,
        start_line=lines[0] + 1,
        prefix="\n".join(raw[lines[0] : cut]),
        target="\n".join(raw[cut : lines[-1] + 1]),
    )


def _normal(text: str) -> list[str]:
    lines = [line.strip() for line in text.splitlines()]
    return [line for line in lines if line and not line.startswith("```")]


def similarity(reply: str, snippet: Snippet) -> float:
    """How closely ``reply`` reproduces the snippet's target, from 0 to 1.

    Indentation, blank lines and code fences are ignored, a repeated prefix is dropped,
    and the reply is cut to the target's length so that writing on does not lower it.
    """
    target = _normal(snippet.target)
    prefix = _normal(snippet.prefix)
    got = _normal(reply)
    if got[: len(prefix)] == prefix:
        got = got[len(prefix) :]
    got = got[: len(target)]
    matcher = difflib.SequenceMatcher(None, "\n".join(got), "\n".join(target), autojunk=False)
    return round(matcher.ratio(), 4)
