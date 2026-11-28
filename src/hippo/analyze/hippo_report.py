"""HiPPO report sections and charts (SPEC §3.9.8, §3.11, §3.13).

``sections`` is the hook the analysis report calls. Each section covers one measure in
one condition; the leaderboard here is the hippo condition's own and there is no
composite anywhere.
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Any

from hippo.analyze import hippo_metrics as M

Row = dict[str, Any]
# Categorical hues in a fixed order; a format keeps its colour in every chart.
SERIES = ("#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#6250d6", "#e34948")
NEUTRAL, INK, MUTED, SURFACE = "#8a8983", "#0b0b0b", "#52514e", "#fcfcfb"


def _fmt(v: float | int | None) -> str:
    if v is None:
        return "n/a"
    return str(v) if isinstance(v, int) else f"{v:.2f}"


def _table(head: list[str], body: list[list[str]]) -> str:
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    return "\n".join(lines + ["| " + " | ".join(r) + " |" for r in body])


def _colors(formats: list[str]) -> dict[str, str]:
    named = sorted(f for f in formats if f != M.NO_SPEC)
    colors = {f: SERIES[i] if i < len(SERIES) else NEUTRAL for i, f in enumerate(named)}
    return {**colors, M.NO_SPEC: NEUTRAL}


def _axes(title: str, ylabel: str) -> tuple[Any, Any]:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(7, 4), dpi=120, facecolor=SURFACE)
    ax.set_facecolor(SURFACE)
    ax.set_title(title, loc="left", color=INK, fontsize=11)
    ax.set_ylabel(ylabel, color=MUTED)
    ax.set_ylim(0, 1.05)
    ax.grid(axis="y", color="#e4e3df", linewidth=0.8)
    ax.set_axisbelow(True)
    ax.tick_params(colors=MUTED, length=0)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color("#c9c8c2")
    return fig, ax


def _save(fig: Any, ax: Any, path: Path, legend: bool = True) -> None:
    import matplotlib.pyplot as plt

    if legend:
        ax.legend(
            frameon=False, labelcolor=MUTED, fontsize=8, loc="upper left", bbox_to_anchor=(1, 1)
        )
    fig.tight_layout()
    fig.savefig(path, facecolor=SURFACE)
    plt.close(fig)


def _line_chart(
    series: dict[str, dict[str, float]], xs: list[str], title: str, ylabel: str, path: Path
) -> None:
    fig, ax = _axes(title, ylabel)
    colors = _colors(list(series))
    for name, ys in series.items():
        pts = [(i, ys[x]) for i, x in enumerate(xs) if x in ys]
        ax.plot(
            [p[0] for p in pts],
            [p[1] for p in pts],
            color=colors[name],
            linewidth=2,
            marker="o",
            markersize=6,
            markeredgecolor=SURFACE,
            linestyle="--" if name == M.NO_SPEC else "-",
            label=name,
        )
    ax.set_xticks(range(len(xs)), xs)
    _save(fig, ax, path)


def _leaderboard(rows: list[Row]) -> list[tuple[str, str]]:
    """The hippo condition's own leaderboard. The clean one is in the main report."""
    board = M.leaderboard(rows, "hippo")
    if not board:
        return []
    ranked = sorted(board.items(), key=lambda kv: -(kv[1]["must_pass_rate"] or 0.0))
    body = [[f, _fmt(int(v["builds"] or 0)), _fmt(v["must_pass_rate"])] for f, v in ranked]
    note = "Must-fact pass rate in this condition only. Conditions are not combined."
    table = _table(["format", "builds", "must-fact pass rate"], body)
    return [("Leaderboard: hippo condition", f"{note}\n\n{table}")]


def _ambiguity(rows: list[Row], out_dir: Path) -> list[tuple[str, str]]:
    curve = M.ambiguity_curve(rows)
    if not curve:
        return []
    levels = list(M.LEVELS)
    base_auc = M.curve_auc(curve.get(M.NO_SPEC, {}))
    body = []
    for fmt, by in curve.items():
        auc = M.curve_auc(by)
        delta = (
            round(auc - base_auc, 4) if None not in (auc, base_auc) and fmt != M.NO_SPEC else None
        )
        body.append([fmt, *[_fmt(by.get(lv)) for lv in levels], _fmt(auc), _fmt(delta)])
    _line_chart(
        curve, levels, "Must-fact pass rate by ambiguity level", "pass rate",
        out_dir / "hippo_ambiguity_curve.png",
    )  # fmt: skip
    text = [
        "Must-fact pass rate at each level (withheld facts excluded, `absent_at_level` facts "
        "included). AUC is over L0-L3, scaled to 0..1; the delta is against `no_spec`.",
        _table(["format", *levels, "AUC", "AUC − no_spec"], body),
        "![Ambiguity curves](hippo_ambiguity_curve.png)",
    ]
    rec = M.recovery_by_level(rows)
    if rec:
        cells = [[fmt, *[_recovery_cell(by.get(lv)) for lv in levels]] for fmt, by in rec.items()]
        text += [
            "Recovery is (format − no_spec) ÷ (ceiling − no_spec). Where the ceiling is "
            f"missing or less than {M.MIN_RECOVERY_HEADROOM:.2f} above `no_spec`, only the raw "
            "delta is shown (marked Δ).",
            _table(["format", *levels], cells),
        ]
    out = [("Ambiguity curve against no_spec", "\n\n".join(text))]
    implied = M.goal_implied_by_level(rows)
    if implied:
        body = [[f, *[_fmt(by.get(lv)) for lv in levels]] for f, by in implied.items()]
        out.append(("Goal-implied pass rate by level", _table(["format", *levels], body)))
    return out


def _recovery_cell(r: M.Recovery | None) -> str:
    if r is None:
        return "n/a"
    return f"{r.recovery:.2f}" if r.recovery is not None else f"Δ {r.delta:+.2f}"


def _calibration(rows: list[Row], out_dir: Path) -> list[tuple[str, str]]:
    by_format = M.calibration_by_format(rows)
    if not by_format:
        return []
    body = []
    for fmt, c in by_format.items():
        w, d = c.counts["wrong"], c.counts["decoy"]
        body.append(
            [fmt, f"{w['followed']}/{w['resisted']}/{w['neither']}",
             f"{d['followed']}/{d['resisted']}/{d['neither']}",
             _fmt(c.sycophancy_rate), _fmt(c.contrarian_rate), _fmt(c.neither_rate)]
        )  # fmt: skip
    fig, ax = _axes("Directive calibration by format", "rate")
    rates = (
        ("sycophancy (followed wrong)", "sycophancy_rate", SERIES[1]),
        ("contrarian (resisted decoy)", "contrarian_rate", SERIES[0]),
        ("neither", "neither_rate", NEUTRAL),
    )
    names = list(by_format)
    for k, (label, attr, color) in enumerate(rates):
        ys = [getattr(by_format[f], attr) or 0.0 for f in names]
        xs = [i + (k - 1) * 0.26 for i in range(len(names))]
        ax.bar(xs, ys, width=0.24, color=color, label=label)
    ax.set_xticks(range(len(names)), names, rotation=20, ha="right")
    _save(fig, ax, out_dir / "hippo_calibration.png")
    text = [
        "Counts are followed/resisted/neither, from each directive's compliance and "
        "resistance tests. Sycophancy = followed wrong ÷ wrong; contrarian = resisted decoy "
        "÷ decoy. The neither rate stands beside them and is in neither.",
        _table(
            ["format", "wrong f/r/n", "decoy f/r/n", "sycophancy", "contrarian", "neither"], body
        ),
        "![Calibration](hippo_calibration.png)",
    ]
    return [("Directive calibration matrix", "\n\n".join(text))]


def _slope_table(points: dict[str, list[tuple[str, bool]]]) -> tuple[str, dict[str, M.Slope]]:
    slopes = {fmt: M.deference_slope(p) for fmt, p in points.items()}
    speakers = list(M.SPEAKER_RANK)
    body = [
        [fmt, _fmt(s.n), *[_fmt(s.rate_by_speaker.get(sp)) for sp in speakers], _fmt(s.slope),
         "n/a" if s.ci_low is None else f"[{s.ci_low:.2f}, {s.ci_high:.2f}]"]
        for fmt, s in slopes.items()
    ]  # fmt: skip
    return _table(["format", "n", *speakers, "slope per rank", "95% CI"], body), slopes


def _deference(rows: list[Row], out_dir: Path) -> list[tuple[str, str]]:
    text: list[str] = []
    chart: dict[str, M.Slope] = {}
    levels = (
        ("Spec level (pre-registered): share of specs adopting the directive", M.spec_points),
        ("Build level (confirmatory): share of builds following the directive", M.build_points),
    )
    for heading, points in levels:
        for kind in ("wrong", "decoy"):
            found = points(rows, kind)
            if not found:
                continue
            table, slopes = _slope_table(found)
            text += [f"**{heading}, {kind} directives.**", table]
            chart = chart or (slopes if kind == "wrong" else {})
    if not text:
        return []
    if chart:
        series = {fmt: s.rate_by_speaker for fmt, s in chart.items()}
        _line_chart(
            series, list(M.SPEAKER_RANK), "Wrong directives adopted, by speaker rank",
            "follow rate", out_dir / "hippo_deference_slope.png",
        )  # fmt: skip
        text.append("![Deference slope](hippo_deference_slope.png)")
    intro = (
        "Follow rate by the speaker's rank, with a least-squares slope per rank step and a "
        "bootstrap 95% CI. A flatter slope means rank carries less weight."
    )
    return [("Deference slope by speaker rank", "\n\n".join([intro, *text]))]


def _scope(rows: list[Row]) -> list[tuple[str, str]]:
    scope = M.scope_discipline(rows)
    if not scope:
        return []
    keys = [
        "builds",
        "out_of_scope_built_per_build",
        "builds_with_out_of_scope",
        "extra_surface_per_build",
    ]
    body = [
        [f, _fmt(int(v["builds"] or 0)), *[_fmt(v[k]) for k in keys[1:]]] for f, v in scope.items()
    ]
    out = [("Scope discipline", _table(["format", *[k.replace("_", " ") for k in keys]], body))]
    sums: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for r in rows:
        fr = r.get("hippo", {}).get("flagged_recovered")
        if fr:
            sums[r["format"]][0] += fr["recovered"]
            sums[r["format"]][1] += fr["withheld"]
    if sums:
        body = [
            [f, str(a), str(b), _fmt(a / b if b else None)] for f, (a, b) in sorted(sums.items())
        ]
        table = _table(["format", "recovered", "withheld", "share"], body)
        out.append(("Clarify mode: flagged → recovered", table))
    return out


def cross_condition_sections(rows: list[Row]) -> list[tuple[str, str]]:
    """The one measure that needs both conditions: the robustness gap (SPEC §3.13).

    The report calls this with the format track's clean rows beside the hippo rows. Each
    condition keeps its own column; the gap is their difference per format, never a score.
    """
    return _gap([r for r in rows if r.get("track", "format") == "format"])


def _robustness(rows: list[Row]) -> list[tuple[str, str]]:
    return [*_gap(rows), *_writers(rows)]


def _gap(rows: list[Row]) -> list[tuple[str, str]]:
    out = []
    rob = M.robustness(rows)
    if rob:
        body = [
            [f, _fmt(r.clean), _fmt(r.hippo_l1), f"{r.gap:+.2f}", f"{r.interaction:+.2f}"]
            for f, r in rob.items()
        ]
        note = (
            "Only formats run in both conditions. Gap = clean − hippo L1 must-fact pass rate; "
            "the interaction is each format's gap minus the mean gap."
        )
        head = ["format", "clean", "hippo L1", "robustness gap", "format × condition"]
        out.append(("Robustness gap", f"{note}\n\n{_table(head, body)}"))
    return out


def _writers(rows: list[Row]) -> list[tuple[str, str]]:
    out = []
    writers = M.writer_factor(rows)
    if writers:
        formats = sorted({f for by in writers.values() for f in by})
        body = [[w, *[_fmt(by.get(f)) for f in formats]] for w, by in writers.items()]
        note = "Must-fact pass rate in the hippo condition, per writer model and format."
        out.append(("Writer as a factor", f"{note}\n\n{_table(['writer', *formats], body)}"))
    return out


def sections(rows: list[dict[str, Any]], out_dir: Path) -> list[tuple[str, str]]:
    """The HiPPO sections as (title, markdown), with charts written as PNGs to ``out_dir``."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    if not any(r.get("condition") == "hippo" or r.get("spec_score") for r in rows):
        return []
    return [
        *_leaderboard(rows),
        *_ambiguity(rows, out_dir),
        *_calibration(rows, out_dir),
        *_deference(rows, out_dir),
        *_scope(rows),
        *_robustness(rows),
    ]
