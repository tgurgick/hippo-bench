"""Length stats for a spec. Length is a confound, so every spec records them (SPEC §3.4)."""

from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass

CHARS_PER_TOKEN = 4


@dataclass(frozen=True)
class SpecStats:
    tokens: int
    words: int
    sections: int

    def as_dict(self) -> dict[str, int]:
        return asdict(self)


def estimate_tokens(text: str) -> int:
    """An estimate, not a count: characters / 4, rounded up.

    There is no tokenizer dependency and specs go to builders from more than one
    provider, so no single exact count exists. The estimate is the same function of the
    text for every format, which is what a length covariate needs.
    """
    return math.ceil(len(text) / CHARS_PER_TOKEN)


def count_sections(text: str) -> int:
    """Markdown ATX headings, ignoring lines inside fenced code blocks."""
    sections, fenced = 0, False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
        elif not fenced and re.match(r"#{1,6} \S", line):
            sections += 1
    return sections


def spec_stats(text: str) -> SpecStats:
    return SpecStats(
        tokens=estimate_tokens(text), words=len(text.split()), sections=count_sections(text)
    )
