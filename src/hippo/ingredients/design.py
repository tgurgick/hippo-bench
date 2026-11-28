"""The composed design: a 2^(11-6) fractional factorial, 32 runs, resolution IV.

Five base columns are run as a full factorial; six more are products of base columns
(the generators). A resolution IV design keeps every main effect clear of every
two-factor interaction, but it aliases two-factor interactions with each other, so the
interactions of interest are named up front and checked to be clear of one another
(SPEC §3.10, D-012).
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import combinations, product

from hippo.ingredients.taxonomy import INGREDIENT_IDS

DESIGN = "fractional_factorial"
RESOLUTION = 4  # check_design proves it on the design matrix
BASE = "ABCDE"
# Six generators for the columns F..L (I is skipped, as is usual). Every word of the
# defining relation they produce has four or more letters, which check_design proves
# from the design matrix rather than taking on trust.
DEFAULT_GENERATORS: tuple[tuple[str, str], ...] = (
    ("F", "ABC"),
    ("G", "BCD"),
    ("H", "CDE"),
    ("J", "ACD"),
    ("K", "ADE"),
    ("L", "BDE"),
)
DEFAULT_INTERACTIONS: tuple[tuple[str, str], ...] = (("goal", "examples"),)

Pair = tuple[str, str]


@dataclass(frozen=True)
class DesignRun:
    id: str  # "c00".."c31", in standard (Yates) order of the base columns
    toggles: dict[str, bool]

    @property
    def format_id(self) -> str:
        return f"composed-{self.id}"


@dataclass(frozen=True)
class Design:
    factors: tuple[str, ...]  # ingredient ids, in column order A, B, ...
    generators: tuple[tuple[str, str], ...]
    interactions: tuple[Pair, ...]
    runs: tuple[DesignRun, ...]


class DesignError(ValueError):
    def __init__(self, problems: list[str]) -> None:
        super().__init__("the composed design is not usable:\n- " + "\n- ".join(problems))
        self.problems = problems


def build_runs(
    factors: tuple[str, ...], generators: tuple[tuple[str, str], ...]
) -> tuple[DesignRun, ...]:
    """The runs for ``factors`` assigned to the columns A..E then the generated columns."""
    letters = list(BASE) + [g[0] for g in generators]
    if len(factors) != len(letters) or len(set(letters)) != len(letters):
        raise DesignError(
            [f"{len(factors)} factors need {len(factors)} distinct columns; got {letters}"]
        )
    for name, word in generators:
        if not word or set(word) - set(BASE):
            raise DesignError([f"generator {name}={word} must be a product of the base {BASE}"])
    runs: list[DesignRun] = []
    # The last base column varies fastest, so run c00 has every base column off.
    for n, levels in enumerate(product((-1, 1), repeat=len(BASE))):
        col = dict(zip(BASE, levels, strict=True))
        for name, word in generators:
            sign = 1
            for letter in word:
                sign *= col[letter]
            col[name] = sign
        toggles = {f: col[c] == 1 for f, c in zip(factors, letters, strict=True)}
        runs.append(DesignRun(id=f"c{n:02d}", toggles=toggles))
    return tuple(runs)


def _column(runs: tuple[DesignRun, ...], effect: tuple[str, ...]) -> tuple[int, ...]:
    """The contrast column of a main effect (one factor) or an interaction (several)."""
    out: list[int] = []
    for run in runs:
        sign = 1
        for f in effect:
            sign *= 1 if run.toggles[f] else -1
        out.append(sign)
    return tuple(out)


def _aliased(a: tuple[int, ...], b: tuple[int, ...]) -> bool:
    return a == b or a == tuple(-x for x in b)


def check_design(
    runs: tuple[DesignRun, ...], factors: tuple[str, ...], interactions: tuple[Pair, ...]
) -> list[str]:
    """Every reason this design fails resolution IV or confounds the named interactions.

    Checked on the design matrix itself: two effects are aliased when their contrast
    columns are equal or opposite. An empty list is the proof that no main effect is
    aliased with another main effect or with any two-factor interaction, and that the
    interactions of interest are not aliased with each other.
    """
    problems: list[str] = []
    if len(runs) != 32 or len({tuple(sorted(r.toggles.items())) for r in runs}) != len(runs):
        problems.append(f"expected 32 distinct runs, got {len(runs)}")
    main = {f: _column(runs, (f,)) for f in factors}
    two = {pair: _column(runs, pair) for pair in combinations(factors, 2)}
    for f, col in main.items():
        if sum(col) != 0:
            problems.append(f"{f} is not balanced: on in {col.count(1)} of {len(col)} runs")
    for f, g in combinations(factors, 2):
        if _aliased(main[f], main[g]):
            problems.append(f"main effects {f} and {g} are aliased")
    for f, col in main.items():
        for (g, h), inter in two.items():
            if _aliased(col, inter):
                problems.append(f"main effect {f} is aliased with the interaction {g} x {h}")
    for a, b in interactions:
        if a == b or a not in factors or b not in factors:
            problems.append(f"interaction {a} x {b} does not name two different ingredients")
    named = [p for p in interactions if p[0] != p[1] and set(p) <= set(factors)]
    for p, q in combinations(named, 2):
        if set(p) == set(q):
            problems.append(f"interaction {p[0]} x {p[1]} is named twice")
        elif _aliased(_column(runs, p), _column(runs, q)):
            problems.append(
                f"interactions of interest {p[0]} x {p[1]} and {q[0]} x {q[1]} are aliased"
            )
    return problems


def check_supported(design: str, resolution: int) -> None:
    """Raise ``ValueError`` unless ``make_design`` produces the design a config asks for."""
    if (design, resolution) != (DESIGN, RESOLUTION):
        raise ValueError(
            f"composed: {{design: {design}, resolution: {resolution}}} is not supported; the "
            f"composed runs are a {DESIGN} design of resolution {RESOLUTION} (32 runs). "
            f"Set composed to {{design: {DESIGN}, resolution: {RESOLUTION}}}"
        )


def aliases_of(design: Design, pair: Pair) -> list[Pair]:
    """The other two-factor interactions a named interaction cannot be told apart from."""
    col = _column(design.runs, pair)
    return [
        other
        for other in combinations(design.factors, 2)
        if set(other) != set(pair) and _aliased(col, _column(design.runs, other))
    ]


def make_design(
    interactions: tuple[Pair, ...] = DEFAULT_INTERACTIONS,
    generators: tuple[tuple[str, str], ...] = DEFAULT_GENERATORS,
    factors: tuple[str, ...] = INGREDIENT_IDS,
) -> Design:
    """The 32 composed configurations, deterministic for the same arguments.

    Ingredients take the columns in ``factors`` order. If that assignment aliases two of
    the named interactions with each other, the order is rotated until one assignment
    keeps them clear; the generators are never changed silently. Raises ``DesignError``
    when the generators do not give resolution IV, or no rotation clears the interactions.
    """
    problems: list[str] = []
    for shift in range(len(factors)):
        order = factors[shift:] + factors[:shift]
        runs = build_runs(order, generators)
        problems = check_design(runs, order, interactions)
        if not problems:
            return Design(
                factors=order, generators=generators, interactions=interactions, runs=runs
            )
        if not all("interactions of interest" in p for p in problems):
            break  # a resolution or input problem; reassigning columns cannot fix it
    raise DesignError(problems)
