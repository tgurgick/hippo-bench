"""Swirl: how much builds from the same spec disagree with each other (SPEC §3.7 item 9).

Computed per cell, across seeds, and only for standard-budget cells with enough seeds.
The caller always shows it beside the cell's pass rate, because builds that all fail
the same way look falsely consistent.
"""

from __future__ import annotations

from collections.abc import Sequence
from itertools import combinations
from typing import Any

Row = dict[str, Any]


def outcome_divergence(vectors: Sequence[Sequence[bool]]) -> float | None:
    """Mean pairwise Hamming distance, as a fraction of the tests."""
    if len(vectors) < 2 or not vectors[0]:
        return None
    width = len(vectors[0])
    if any(len(v) != width for v in vectors):
        raise ValueError("test vectors must cover the same tests; align them first")
    pairs = list(combinations(vectors, 2))
    return sum(sum(x != y for x, y in zip(a, b, strict=True)) / width for a, b in pairs) / len(
        pairs
    )


def mean_pass_rate(vectors: Sequence[Sequence[bool]]) -> float | None:
    cells = [x for v in vectors for x in v]
    return sum(cells) / len(cells) if cells else None


def normalized_divergence(divergence: float | None, p: float | None) -> float | None:
    """Divergence ÷ 2p(1−p): 1 when seeds disagree as much as chance predicts.

    Undefined (``None``) when p is 0 or 1.
    """
    if divergence is None or p is None or p <= 0.0 or p >= 1.0:
        return None
    return divergence / (2.0 * p * (1.0 - p))


def surface_divergence(surfaces: Sequence[Sequence[str]]) -> float | None:
    """Mean pairwise Jaccard distance of the surface built beyond ``interface.md``."""
    if len(surfaces) < 2:
        return None
    distances = []
    for a, b in combinations([set(s) for s in surfaces], 2):
        union = a | b
        distances.append(1.0 - len(a & b) / len(union) if union else 0.0)
    return sum(distances) / len(distances)


def pass_vectors(rows: Sequence[Row]) -> list[list[bool]]:
    """Pass/fail per test, aligned on every test any seed reported.

    Anything that is not a pass, including a test a seed never reported, is a fail.
    """
    results = [r.get("test_results") or {} for r in rows]
    test_ids = sorted({t for res in results for t in res})
    return [[res.get(t) == "pass" for t in test_ids] for res in results]


def cell_swirl(rows: Sequence[Row], budget_profile: str, swirl_seeds: int = 5) -> Row:
    """The swirl columns of one cell, with ``swirl_status`` saying why any are missing."""
    out: Row = {
        "swirl_pass_rate": None,
        "outcome_divergence": None,
        "normalized_divergence": None,
        "surface_divergence": None,
    }
    if budget_profile != "standard":
        return out | {"swirl_status": "not computed: swirl uses standard-budget cells only"}
    # One row per seed: merged passes can repeat a seed, and a seed paired with its own
    # repeat would count as agreement.
    rows = list({r.get("seed"): r for r in rows}.values())
    if len(rows) < swirl_seeds:
        return out | {
            "swirl_status": f"not computed: {len(rows)} seeds, needs at least {swirl_seeds}"
        }
    vectors = pass_vectors(rows)
    if not vectors[0]:
        return out | {"swirl_status": "not computed: no per-test results in these rows"}
    p = mean_pass_rate(vectors)
    divergence = outcome_divergence(vectors)
    out["swirl_pass_rate"] = p
    out["outcome_divergence"] = divergence
    out["normalized_divergence"] = normalized_divergence(divergence, p)
    status = "ok"
    if out["normalized_divergence"] is None:
        status = f"normalized divergence undefined: the cell's test pass rate is {p:.0f}"
    with_drift = [r["drift"] for r in rows if r.get("drift") is not None]
    if len(with_drift) >= swirl_seeds:
        out["surface_divergence"] = surface_divergence(
            [d.get("extra_surface") or [] for d in with_drift]
        )
    else:
        status += f"; surface divergence needs drift on at least {swirl_seeds} seeds"
    return out | {"swirl_status": status}
