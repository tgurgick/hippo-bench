"""Tag a spec with ingredient presence and amount (SPEC §3.10).

Deterministic rules run first. A judge is asked only about ingredients whose rules found
nothing and cannot prove absence (``judge_fallback`` in the taxonomy). The amount is the
share of the spec's tokens that sit in the tagged passages; 0 means absent.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from hippo.extract.judge import BudgetExceeded
from hippo.ingredients.taxonomy import Ingredient, Taxonomy
from hippo.llm.base import LLMClient, Usage
from hippo.store import hash_text

JUDGE_PROMPT = (Path(__file__).parent / "tagger_judge.md").read_text().strip()
JUDGE_PROMPT_HASH = hash_text(JUDGE_PROMPT)

Span = tuple[int, int]

_TOKEN = re.compile(r"\w+|[^\w\s]")
_HEADER = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_FENCE = re.compile(r"^\s*(```|~~~)")
_TABLE_ROW = re.compile(r"^\s*\|")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


@dataclass(frozen=True)
class Line:
    start: int
    end: int
    text: str
    in_fence: bool
    header_level: int  # 0 when the line is not a markdown header
    header_title: str


@dataclass
class SpecTags:
    """``ingredients`` is the value for ``SpecRow.ingredients`` in ``grade/schema.py``."""

    ingredients: dict[str, float]
    decided_by: dict[str, str]  # "rules" | "judge" | "undecided" (no judge was given)
    usage: Usage = field(default_factory=Usage)

    def present(self) -> dict[str, bool]:
        return {k: v > 0 for k, v in self.ingredients.items()}


def count_tokens(text: str) -> int:
    return len(_TOKEN.findall(text))


def split_lines(text: str) -> list[Line]:
    lines: list[Line] = []
    pos, fenced = 0, False
    for raw in text.splitlines(keepends=True):
        body = raw.rstrip("\n")
        is_fence = bool(_FENCE.match(body))
        m = None if (fenced or is_fence) else _HEADER.match(body)
        lines.append(
            Line(
                start=pos,
                end=pos + len(raw),
                text=body,
                in_fence=fenced or is_fence,
                header_level=len(m.group(1)) if m else 0,
                header_title=m.group(2) if m else "",
            )
        )
        if is_fence:
            fenced = not fenced
        pos += len(raw)
    return lines


def section_spans(lines: list[Line], patterns: list[re.Pattern[str]]) -> list[Span]:
    """Each matching header's section: down to the next header of the same or higher level."""
    spans: list[Span] = []
    for i, line in enumerate(lines):
        if not line.header_level or not any(p.search(line.header_title) for p in patterns):
            continue
        end = lines[-1].end
        for later in lines[i + 1 :]:
            if later.header_level and later.header_level <= line.header_level:
                end = later.start
                break
        spans.append((line.start, end))
    return spans


def _line_spans(lines: list[Line], patterns: list[re.Pattern[str]]) -> list[Span]:
    spans: list[Span] = []
    for i, line in enumerate(lines):
        if line.in_fence or line.header_level or not any(p.search(line.text) for p in patterns):
            continue
        lo = hi = i
        if _TABLE_ROW.match(line.text):  # a matching row tags its whole table
            while lo > 0 and _TABLE_ROW.match(lines[lo - 1].text):
                lo -= 1
            while hi + 1 < len(lines) and _TABLE_ROW.match(lines[hi + 1].text):
                hi += 1
        spans.append((lines[lo].start, lines[hi].end))
    return spans


def _phrase_spans(lines: list[Line], patterns: list[re.Pattern[str]]) -> list[Span]:
    spans: list[Span] = []
    for line in lines:
        if line.in_fence or line.header_level:
            continue
        cuts = [0, *(m.end() for m in _SENTENCE_END.finditer(line.text)), len(line.text)]
        for a, b in zip(cuts, cuts[1:], strict=False):
            if any(p.search(line.text[a:b]) for p in patterns):
                spans.append((line.start + a, line.start + b))
    return spans


def _compile(patterns: list[str]) -> list[re.Pattern[str]]:
    return [re.compile(p, re.IGNORECASE) for p in patterns]


def rule_spans(text: str, ingredient: Ingredient) -> list[Span]:
    """The passages the deterministic rules tag for one ingredient, merged and sorted."""
    lines = split_lines(text)
    if not lines:
        return []
    rules = ingredient.rules
    spans = (
        section_spans(lines, _compile(rules.section_headers))
        + _line_spans(lines, _compile(rules.line_patterns))
        + _phrase_spans(lines, _compile(rules.phrase_patterns))
    )
    return _merge(spans)


def _merge(spans: list[Span]) -> list[Span]:
    merged: list[Span] = []
    for a, b in sorted(spans):
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged


def _share(text: str, spans: list[Span], total: int) -> float:
    if not total:
        return 0.0
    return round(sum(count_tokens(text[a:b]) for a, b in _merge(spans)) / total, 6)


def _judge_spans(
    text: str, ingredient: Ingredient, llm: LLMClient, model: str, usage: Usage, budget_usd: float
) -> list[Span]:
    """Ask the judge; keep only quotes found verbatim, so presence always has evidence."""
    if usage.cost_usd >= budget_usd:
        raise BudgetExceeded(f"tagging budget ${budget_usd:.2f} reached at {ingredient.id}")
    user = (
        f'<ingredient id="{ingredient.id}">\n{ingredient.name}\n{ingredient.definition}\n'
        f"</ingredient>\n\n<spec>\n{text}\n</spec>"
    )
    resp = llm.complete(
        model=model,
        system=JUDGE_PROMPT,
        messages=[{"role": "user", "content": user}],
        max_tokens=2000,
    )
    usage.add(resp.usage)
    m = re.search(r"\{.*\}", resp.text, re.S)
    if not m:
        raise ValueError(f"tagging judge reply holds no JSON object: {resp.text[:200]!r}")
    reply = json.loads(m.group(0))
    if reply.get("present") is not True:
        return []
    spans: list[Span] = []
    for quote in reply.get("quotes") or []:
        q = str(quote).strip()
        at = text.find(q) if q else -1
        if at >= 0:
            spans.append((at, at + len(q)))
    return spans


def tag_spec(
    text: str,
    taxonomy: Taxonomy,
    llm: LLMClient | None = None,
    model: str = "",
    budget_usd: float = 0.0,
) -> SpecTags:
    """Tag one spec. Without ``llm`` only the rules run and the ingredients they cannot
    decide are reported absent and marked ``undecided``.

    With ``llm``, at most one judge call is made per ``judge_fallback`` ingredient, and
    ``BudgetExceeded`` is raised before a call once spend has reached ``budget_usd``.
    """
    total = count_tokens(text)
    tags = SpecTags(ingredients={}, decided_by={})
    for ingredient in taxonomy.ingredients:
        spans = rule_spans(text, ingredient)
        decided = "rules"
        if not spans and ingredient.judge_fallback:
            if llm is None:
                decided = "undecided"
            else:
                spans = _judge_spans(text, ingredient, llm, model, tags.usage, budget_usd)
                decided = "judge"
        tags.ingredients[ingredient.id] = _share(text, spans, total)
        tags.decided_by[ingredient.id] = decided
    return tags


def judge_calls_worst_case(taxonomy: Taxonomy) -> int:
    return sum(1 for i in taxonomy.ingredients if i.judge_fallback)
