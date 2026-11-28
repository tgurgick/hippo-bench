"""Hedge density: weasel phrases per 1,000 words (SPEC §3.9.7).

Deterministic and diagnostic only. It is never an input to any score, because hedging
about a real unknown is the right thing for a spec to do.
"""

from __future__ import annotations

import re

HEDGE_PHRASES: tuple[str, ...] = (
    "and so on",
    "as appropriate",
    "as needed",
    "could potentially",
    "fairly",
    "generally",
    "ideally",
    "if possible",
    "if time permits",
    "in general",
    "it seems",
    "kind of",
    "maybe",
    "might",
    "more or less",
    "perhaps",
    "possibly",
    "probably",
    "roughly",
    "somewhat",
    "sort of",
    "tbd",
    "to be determined",
    "typically",
    "usually",
    "we believe",
    "we think",
    "when appropriate",
    "where feasible",
    "where possible",
)
# Longest first, so "could potentially" is one hedge and not also a shorter one.
_PATTERN = re.compile(
    r"\b(?:"
    + "|".join(re.escape(p) for p in sorted(HEDGE_PHRASES, key=len, reverse=True))
    + r")\b",
    re.I,
)


def hedge_count(text: str) -> int:
    return len(_PATTERN.findall(text))


def hedge_density(text: str) -> float:
    """Hedges per 1,000 words; 0.0 for an empty text."""
    words = len(text.split())
    return round(1000 * hedge_count(text) / words, 3) if words else 0.0
