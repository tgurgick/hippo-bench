"""M6 part 2: swirl, stats, families, charts and the report, on synthetic grade rows."""

import random
import sys
import types
from typing import Any

import pandas as pd
import pytest
import typer
from typer.testing import CliRunner

from hippo.analyze.examples import lost_facts, median_trajectories, spec_excerpt
from hippo.analyze.families import FAMILIES
from hippo.analyze.frame import builds_frame, cells_frame, load_rows
from hippo.analyze.mixed import fit_mixed_model
from hippo.analyze.pairwise import bradley_terry, bt_leaderboard, cost_efficiency
from hippo.analyze.report import build_report
from hippo.analyze.stats import apply_holm, bootstrap_ci, contrasts, format_summary, holm
from hippo.analyze.swirl import (
    cell_swirl,
    normalized_divergence,
    outcome_divergence,
    surface_divergence,
)
from hippo.commands.analyze import command
from hippo.config import dump_config
from hippo.grade.schema import GradeRow
from hippo.pipeline import run_experiment
from hippo.store import Store

QUALITY = {"raw_facts": 0.45, "classic_prd": 0.65, "user_stories": 0.85}
OPTIONAL = (
    "rubric",
    "hygiene",
    "drift",
    "trajectory",
    "churn",
    "clarify",
    "change_request",
    "budget_profile",
    "condition",
    "track",
)
N_TESTS = 20
# Fact i maps to tests 2i and 2i+1. F-09 and F-10 are goal-implied.
FACTS = [
    (f"F-{i + 1:02d}", "must" if i < 6 else "should", "edge_case" if i % 2 else "functional")
    for i in range(10)
]


def _tally(outcomes: list[str]) -> dict[str, Any]:
    passed = outcomes.count("pass")
    return {
        "pass": passed,
        "total": len(outcomes),
        "pass_rate": passed / len(outcomes) if outcomes else None,
    }


def synthetic_row(
    rng: random.Random, task: str, fmt: str, seed: int, profile: str, quality: float
) -> dict[str, Any]:
    q = quality * (0.6 if profile == "tight" else 1.0)
    tests = {f"test_x.py::test_{i:02d}": "pass" if rng.random() < q else "fail" for i in range(20)}
    values = list(tests.values())
    outcomes = {
        fid: "pass" if values[2 * i] == values[2 * i + 1] == "pass" else "fail"
        for i, (fid, _, _) in enumerate(FACTS)
    }
    stated = FACTS[:8]
    turns = rng.randint(8, 30)
    points = [
        {"turn": t, "must_pass_rate": round(min(1.0, q * t / turns), 3)}
        for t in range(5, turns + 1, 5)
    ]
    return {
        "run_id": f"{task}-{fmt}-{profile}-{seed}",
        "task": task,
        "format": fmt,
        "builder": "bare",
        "model": "mock-builder-1",
        "seed": seed,
        "pass_label": "main",
        "condition": "clean",
        "track": "format",
        "budget_profile": profile,
        "tests": {"total": N_TESTS, "pass_rate": values.count("pass") / N_TESTS},
        "facts": {
            "must": _tally([outcomes[f] for f, p, _ in stated if p == "must"]),
            "should": _tally([outcomes[f] for f, p, _ in stated if p == "should"]),
            "could": _tally([]),
            "by_category": {
                c: _tally([outcomes[f] for f, _, cat in stated if cat == c])
                for c in ("edge_case", "functional")
            },
            "outcomes": outcomes,
        },
        "goal_implied": _tally([outcomes["F-09"], outcomes["F-10"]]),
        "test_results": tests,
        "usage": {
            "input_tokens": 1000 * turns,
            "output_tokens": 200 * turns,
            "cost_usd": round(0.05 * turns * (1.5 - quality), 4),
            "turns": turns,
            "wall_s": 3.0 * turns,
        },
        "spec": {
            "tokens": rng.randint(400, 2000),
            "words": 500,
            "sections": 4,
            "fidelity_coverage": round(rng.uniform(0.85, 1.0), 3),
            "fidelity_failed": False,
        },
        "exit_reason": "done",
        "rubric": {"met": rng.randint(0, 3), "partial": 1, "not_met": 1, "verdicts": {}},
        "hygiene": {"runs": True, "lint_errors": 0, "has_readme": True, "files": 3},
        "drift": {"extra_surface": rng.sample(["--json", "--verbose", "stats", "undo"], 2)},
        "trajectory": {"points": points, "turns_to_first_must_pass": 5, "auc": 0.5},
        "churn": {"lines_added": 200, "lines_reworked": 40, "final_lines": 160, "ratio": 0.25},
        "clarify": {"questions": rng.randint(0, 2), "rounds_before_last_question": 1},
        "change_request": None
        if profile == "tight"
        else {
            "id": "CR-1",
            "pass_rate": round(rng.uniform(0.3, 1.0), 3),
            "regression_rate": round(rng.uniform(0.0, 0.2), 3),
            "turns": rng.randint(3, 10),
            "cost_usd": 0.2,
            "churn": 0.1,
        },
    }


def synthetic_rows(n_tasks: int = 6, seed: int = 7) -> list[dict[str, Any]]:
    """Seeded rows: tasks × three formats × (5 standard + 3 tight seeds), every field set."""
    rng = random.Random(seed)
    return [
        synthetic_row(rng, f"task_{t:02d}", fmt, s, profile, quality)
        for t in range(n_tasks)
        for fmt, quality in QUALITY.items()
        for profile, seeds in (("standard", 5), ("tight", 3))
        for s in range(seeds)
    ]


def m1_only(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: v for k, v in r.items() if k not in OPTIONAL} for r in rows]


@pytest.fixture(scope="module")
def full_report(tmp_path_factory):
    return build_report(synthetic_rows(), tmp_path_factory.mktemp("report"))


# --- swirl ----------------------------------------------------------------------------


def test_swirl_on_hand_computed_vectors():
    vectors = [[True, True, False, False], [True, False, False, False], [True, True, True, False]]
    # Pairwise Hamming fractions: 1/4, 1/4, 2/4 -> mean 1/3. p = 6/12.
    assert outcome_divergence(vectors) == pytest.approx(1 / 3)
    assert normalized_divergence(1 / 3, 0.5) == pytest.approx(2 / 3)
    # Jaccard distances: 1/2, 1/3, 2/3 -> mean 1/2.
    assert surface_divergence([["a", "b"], ["a"], ["a", "b", "c"]]) == pytest.approx(0.5)
    assert surface_divergence([[], []]) == 0.0


def test_normalized_divergence_is_undefined_at_zero_and_one():
    assert normalized_divergence(0.0, 0.0) is None
    assert normalized_divergence(0.0, 1.0) is None
    assert outcome_divergence([[True, False]]) is None


def _swirl_rows(vectors: list[list[bool]]) -> list[dict[str, Any]]:
    return [
        {
            "seed": seed,
            "test_results": {f"t{i}": "pass" if ok else "fail" for i, ok in enumerate(v)},
            "drift": {"extra_surface": ["x"]},
        }
        for seed, v in enumerate(vectors)
    ]


def test_cell_swirl_needs_enough_standard_seeds():
    rows = _swirl_rows([[True, False]] * 3 + [[False, True]] * 2)
    done = cell_swirl(rows, "standard", 5)
    # 6 of 10 pairs differ on both tests; p = 0.5.
    assert done["outcome_divergence"] == pytest.approx(0.6)
    assert done["normalized_divergence"] == pytest.approx(1.2)
    assert done["swirl_pass_rate"] == pytest.approx(0.5)
    assert done["surface_divergence"] == 0.0
    assert done["swirl_status"] == "ok"

    # A seed repeated across merged passes is one seed, not two.
    repeated = cell_swirl(rows[:4] + rows[:1], "standard", 5)
    assert repeated["outcome_divergence"] is None and "4 seeds" in repeated["swirl_status"]
    few = cell_swirl(rows[:4], "standard", 5)
    assert few["outcome_divergence"] is None and "4 seeds" in few["swirl_status"]
    tight = cell_swirl(rows, "tight", 5)
    assert tight["normalized_divergence"] is None and "standard" in tight["swirl_status"]
    same = cell_swirl(_swirl_rows([[True, True]] * 5), "standard", 5)
    assert same["outcome_divergence"] == 0.0 and same["normalized_divergence"] is None
    assert "undefined" in same["swirl_status"]


def test_cells_table_shows_swirl_beside_pass_rate():
    cells = cells_frame(synthetic_rows())
    assert len(cells) == 6 * 3 * 2
    standard = cells[cells["budget_profile"] == "standard"]
    assert standard["normalized_divergence"].notna().all()
    assert standard["tests_pass_rate"].notna().all()
    assert cells[cells["budget_profile"] == "tight"]["outcome_divergence"].isna().all()


# --- stats ----------------------------------------------------------------------------


def test_bootstrap_is_seeded_and_resamples_tasks():
    values = [0.2, 0.4, 0.5, 0.7, 0.9]
    assert bootstrap_ci(values, seed=1) == bootstrap_ci(values, seed=1)
    low, high = bootstrap_ci(values, seed=1)
    assert 0.2 <= low < 0.54 < high <= 0.9

    builds = builds_frame(synthetic_rows())
    standard = builds[builds["budget_profile"] == "standard"]
    summary = format_summary(standard, "must_pass_rate").set_index("format")
    assert summary.loc["user_stories", "n_tasks"] == 6
    assert summary.loc["user_stories", "n_builds"] == 30
    assert summary.loc["raw_facts", "mean"] < summary.loc["user_stories", "mean"]
    pd.testing.assert_frame_equal(summary.reset_index(), format_summary(standard, "must_pass_rate"))


def test_holm_adjustment():
    assert holm([0.01, 0.04, 0.03]) == pytest.approx([0.03, 0.06, 0.06])
    assert holm([]) == []


def test_wilcoxon_is_suppressed_below_ten_tasks():
    builds = builds_frame(synthetic_rows(n_tasks=6))
    rows, reason = contrasts(builds[builds["budget_profile"] == "standard"], "must_pass_rate")
    assert reason is None and {r["format"] for r in rows} == {"classic_prd", "user_stories"}
    for row in apply_holm(rows):
        assert row["p_raw"] is None and row["p_holm"] is None
        assert "suppressed: 6 paired tasks" in row["test"]
        assert row["mean_diff"] > 0  # the effect size is still reported


def test_wilcoxon_runs_with_ten_tasks_and_holm_corrects():
    builds = builds_frame(synthetic_rows(n_tasks=12))
    rows, _ = contrasts(builds[builds["budget_profile"] == "standard"], "must_pass_rate")
    for row in apply_holm(rows):
        assert row["n_tasks"] == 12
        assert 0 < row["p_raw"] <= row["p_holm"] < 0.05


def test_contrasts_say_why_when_the_baseline_is_missing():
    builds = builds_frame([r for r in synthetic_rows() if r["format"] != "raw_facts"])
    rows, reason = contrasts(builds, "must_pass_rate")
    assert rows == [] and "raw_facts" in reason


def test_mixed_model_fits_and_degrades_without_raising():
    builds = builds_frame(synthetic_rows())
    standard = builds[builds["budget_profile"] == "standard"]
    fit = fit_mixed_model(standard)
    assert fit.estimable and fit.exploratory and fit.n_tasks == 6
    assert "log_spec_tokens" in fit.formula and "(1|task)" in fit.formula
    assert all(c["p_value"] is None for c in fit.coefficients)  # fewer than 10 tasks
    terms = {c["term"] for c in fit.coefficients}
    assert "format[user_stories vs raw_facts]" in terms

    one_task = fit_mixed_model(standard[standard["task"] == "task_00"])
    assert not one_task.estimable and "not estimable" in one_task.note
    constant = fit_mixed_model(standard.assign(must_pass_rate=1.0))
    assert not constant.estimable and "constant" in constant.note
    bare = fit_mixed_model(standard.assign(spec_tokens=None, fidelity_coverage=None))
    assert bare.estimable and "log_spec_tokens" not in bare.formula and "dropped" in bare.note

    big = fit_mixed_model(
        builds_frame([r for r in synthetic_rows(12) if r["budget_profile"] == "standard"])
    )
    assert big.estimable and not big.exploratory
    assert all(c["p_value"] is not None for c in big.coefficients)


def test_bradley_terry_recovers_a_planted_order():
    strengths = {"d": 1.0, "c": 2.0, "b": 4.0, "a": 8.0}
    names = sorted(strengths)
    wins = {
        (x, y): 200 * strengths[x] / (strengths[x] + strengths[y])
        for x in names
        for y in names
        if x != y
    }
    fitted = bradley_terry(wins)
    assert sorted(fitted, key=fitted.get, reverse=True) == ["a", "b", "c", "d"]
    assert sum(fitted.values()) == pytest.approx(1.0)
    assert fitted["a"] / fitted["b"] == pytest.approx(2.0, rel=0.05)

    builds = builds_frame(synthetic_rows())
    board = bt_leaderboard(builds[builds["budget_profile"] == "standard"], "must_pass_rate")
    assert board["format"].tolist() == ["user_stories", "classic_prd", "raw_facts"]
    # 6 tasks, 5 builds against 5 builds of each of 2 other formats.
    assert board["comparisons"].tolist() == [300, 300, 300]


def test_bradley_terry_splits_ties_and_survives_a_clean_sweep():
    builds = pd.DataFrame(
        {
            "task": ["t"] * 5,
            "format": ["a", "a", "b", "b", "c"],
            "must_pass_rate": [1.0, 1.0, 1.0, 1.0, 0.0],
        }
    )
    board = bt_leaderboard(builds, "must_pass_rate").set_index("format")
    assert board.loc["a", "bt_strength"] == pytest.approx(board.loc["b", "bt_strength"], rel=0.05)
    assert 0 < board.loc["c", "bt_strength"] < board.loc["a", "bt_strength"]
    assert board.loc["a", "wins"] == 4.0  # four ties with b (0.5 each) and two wins over c


def test_pareto_frontier():
    quality = pd.DataFrame({"format": ["a", "b", "c"], "mean": [0.9, 0.5, 0.6]})
    cost = pd.DataFrame({"format": ["a", "b", "c"], "mean": [2.0, 1.0, 3.0]})
    table = cost_efficiency(quality, cost).set_index("format")
    assert table["on_pareto_frontier"].to_dict() == {"a": True, "b": True, "c": False}
    assert table.loc["a", "pass_rate_per_usd"] == pytest.approx(0.45)


# --- examples -------------------------------------------------------------------------


def test_lost_facts_keep_stated_and_goal_implied_apart(toy):
    implied = [f.id for f in toy.facts if f.goal_implied]
    stated = [f.id for f in toy.facts if not f.goal_implied and f.test_ids]
    lost_id, kept_id = stated[0], stated[1]
    rows = [
        {
            "task": toy.id,
            "format": "raw_facts",
            "facts": {
                "outcomes": {lost_id: "fail", kept_id: "pass", implied[0]: "error" if i else "pass"}
            },
        }
        for i in range(4)
    ]
    statement = next(f.statement for f in toy.facts if f.id == lost_id)
    specs = {(toy.id, "raw_facts"): f"# Spec\n\n- {statement}\n- Something unrelated."}
    tasks = {toy.id: toy}

    lost = lost_facts(rows, tasks, goal_implied=False, spec_texts=specs)["raw_facts"]
    assert [(e["fact_id"], e["failed"], e["builds"]) for e in lost] == [(lost_id, 4, 4)]
    assert lost[0]["statement"] == statement and statement in lost[0]["excerpt"]
    missed = lost_facts(rows, tasks, goal_implied=True)["raw_facts"]
    assert [(e["fact_id"], e["failed"]) for e in missed] == [(implied[0], 3)]
    assert lost_facts(rows, {}, goal_implied=False) == {}
    assert spec_excerpt(statement, "nothing relevant here") is None


def test_median_trajectory_holds_the_last_value():
    rows = [
        {"format": "f", "trajectory": {"points": [{"turn": 5, "must_pass_rate": 0.2}]}},
        {
            "format": "f",
            "trajectory": {
                "points": [
                    {"turn": 5, "must_pass_rate": 0.4},
                    {"turn": 10, "must_pass_rate": 1.0},
                ]
            },
        },
        {"format": "g", "trajectory": None},
    ]
    assert median_trajectories(rows) == {"f": [(5, pytest.approx(0.3)), (10, pytest.approx(0.6))]}


# --- the report -----------------------------------------------------------------------


def test_synthetic_rows_match_the_grade_schema():
    for row in synthetic_rows(n_tasks=1):
        GradeRow.model_validate(row)


def test_full_report_covers_all_six_families(full_report):
    out = full_report.out_dir
    for name in (
        "results.parquet",
        "cells.parquet",
        "report.md",
        "report.html",
        "leaderboard.png",
        "heatmap.png",
        "pareto.png",
        "trajectory.png",
        "profile.png",
    ):
        assert (out / name).stat().st_size > 0, name
    assert all(p.exists() for p in full_report.files)

    results = pd.read_parquet(out / "results.parquet")
    assert len(results) == 6 * 3 * 8 and results["run_id"].is_unique
    assert len(pd.read_parquet(out / "cells.parquet")) == 36

    md = full_report.markdown
    for family in FAMILIES:
        assert f"## {family.title} [" in md
        assert not full_report.tables[f"family:{family.id}"].empty
    for heading in ("[primary]", "[secondary]", "[exploratory]", "Pre-registered metrics"):
        assert heading in md
    assert "suppressed: 6 paired tasks" in md
    assert "No data" not in md and "No chart" not in md
    assert "task definitions were not available" in md  # no tasks were passed

    html = (out / "report.html").read_text()
    assert html.count("data:image/png;base64,") == 5
    assert "<table>" in html and "missing image" not in html and "![" not in html


def test_report_is_deterministic(full_report, tmp_path):
    again = build_report(synthetic_rows(), tmp_path)
    assert again.markdown == full_report.markdown


def test_report_builds_from_m1_only_rows(tmp_path):
    rows = m1_only([r for r in synthetic_rows() if r["budget_profile"] == "standard"])
    report = build_report(rows, tmp_path)
    md = report.markdown
    assert "## Leaderboard" in md and (tmp_path / "report.html").exists()
    for family in ("prioritization", "changeability"):
        assert report.tables[f"family:{family}"].empty
    assert "No data: none of this family's measures are in these rows." in md
    assert "Not in these rows, so skipped" in md  # e.g. rubric, churn
    assert "these rows hold no trajectory" in md
    assert not (tmp_path / "trajectory.png").exists()
    # Swirl still works: it needs only the per-test results and five seeds.
    assert report.tables["family:swirl"]["normalized_divergence"].notna().all()
    assert "surface divergence needs drift" in md


def test_report_builds_from_a_single_build(tmp_path):
    row = m1_only(synthetic_rows(n_tasks=1))[0] | {"test_results": {}}
    md = build_report([row], tmp_path).markdown
    assert "[no CI]" in md and "not estimable" in md
    with pytest.raises(ValueError, match="no grade rows"):
        build_report([], tmp_path)


def test_no_composite_anywhere(full_report):
    names = [m.name for f in FAMILIES for m in f.metrics]
    assert len(names) == len(set(names))  # no metric belongs to two families
    suffixes = ("_ci_low", "_ci_high", "_n_tasks")

    # Each family's table holds that family's metrics and nothing else.
    for family in FAMILIES:
        own = {m.name for m in family.metrics}
        for column in full_report.tables[f"family:{family.id}"].columns.drop("format"):
            base = next((column.removesuffix(s) for s in suffixes if column.endswith(s)), column)
            assert base in own, f"{column} is in the {family.id} table"

    # Every chart axis shows one named metric; the profile has one family per panel.
    by_metric = {m.name: f.id for f in FAMILIES for m in f.metrics}
    profile = next(c for c in full_report.charts if c.file == "profile.png")
    assert [by_metric[panel[0]] for panel in profile.panels] == [f.id for f in FAMILIES]
    known = set(names) | set(pd.read_parquet(full_report.out_dir / "results.parquet").columns)
    for chart in full_report.charts:
        for panel in chart.panels:
            assert set(panel) <= known, f"{chart.file} plots an unnamed quantity: {panel}"
    assert all(len(panel) == 1 for panel in profile.panels)

    # No column anywhere is a blend. `pass_rate_per_usd` is SPEC §3.8's cost-efficiency
    # ratio of two named measures and is the one ratio allowed.
    banned = ("composite", "overall", "combined", "aggregate", "score", "rank", "index")
    columns = [c for t in full_report.tables.values() for c in t.columns]
    columns += list(pd.read_parquet(full_report.out_dir / "results.parquet").columns)
    columns += list(pd.read_parquet(full_report.out_dir / "cells.parquet").columns)
    for column in columns:
        assert not any(word in str(column).lower() for word in banned), column
    headers = [ln for ln in full_report.markdown.splitlines() if ln.startswith("| ")]
    assert not any(w in h.lower() for h in headers for w in ("composite", "overall score"))


def test_extensions_get_only_their_own_rows(tmp_path, monkeypatch):
    rows = synthetic_rows(n_tasks=2)
    hippo_rows = [r | {"condition": "hippo", "run_id": "h" + r["run_id"]} for r in rows[:3]]
    ingredient = [r | {"track": "ingredient", "run_id": "i" + r["run_id"]} for r in rows[:2]]
    everything = rows + hippo_rows + ingredient

    # A None entry makes the import fail as if the module were not installed.
    for name in ("hippo.analyze.hippo_report", "hippo.analyze.ingredient_report"):
        monkeypatch.setitem(sys.modules, name, None)
    report = build_report(everything, tmp_path / "absent")
    assert "Hippo condition: not analysed" in report.markdown
    assert "Ingredient track: not analysed" in report.markdown
    assert report.tables["leaderboard"]["n_builds"].sum() == 2 * 3 * 5  # clean rows only

    seen: dict[str, list[dict[str, Any]]] = {}
    for module_name, key in (
        ("hippo.analyze.hippo_report", "hippo"),
        ("hippo.analyze.ingredient_report", "ingredient"),
    ):
        module = types.ModuleType(module_name)

        def sections(rows, out_dir, key=key):
            seen[key] = rows
            return [(f"Extension {key}", f"{len(rows)} rows for {key}.")]

        module.sections = sections
        monkeypatch.setitem(sys.modules, module_name, module)
    report = build_report(everything, tmp_path / "present")
    assert seen["hippo"] == hippo_rows and seen["ingredient"] == ingredient
    assert report.markdown.index("## Extension hippo") > report.markdown.index("## Most-missed")
    assert "3 rows for hippo." in report.markdown and "not analysed" not in report.markdown


# --- the command ----------------------------------------------------------------------


def test_analyze_command_on_the_toy_experiment(toy, toy_config, tmp_path):
    store = Store(tmp_path / "artifacts")
    # The partial mock build only: it is the one that loses facts.
    toy_config = toy_config.model_copy(update={"builders": toy_config.builders[1:]})
    rows = run_experiment(toy_config, store, echo=lambda _: None)
    config = tmp_path / "toy.yaml"
    config.write_text(dump_config(toy_config))
    # A second pass: the same builds again, which the merge must keep as new builds.
    second = store.named_dir("reports", toy_config.name, "again") / "results.jsonl"
    first = store.root / "reports" / toy_config.name / "main" / "results.jsonl"
    second.write_text(first.read_text().replace('"pass_label": "main"', '"pass_label": "again"'))
    assert len(load_rows([first, first])) == len(rows)  # exact repeats are dropped

    app = typer.Typer()
    app.command()(command)
    args = [str(config), "--store", str(store.root), "--pass-label", "main", "--pass-label"]
    result = CliRunner().invoke(app, [*args, "again"])
    assert result.exit_code == 0, result.output
    out = store.root / "reports" / toy_config.name / "main_again"
    assert len(pd.read_parquet(out / "results.parquet")) == 2 * len(rows)
    md = (out / "report.md").read_text()
    assert "## Leaderboard" in md and "## Most-lost facts per format" in md
    # The partial mock build loses facts; the report names them and quotes the spec.
    lost = next(f for f in toy.facts if not f.goal_implied and f"`{f.id}`" in md)
    assert lost.statement in md and "Closest spec line" in md
    assert "needs at least 5" in pd.read_parquet(out / "cells.parquet")["swirl_status"].iloc[0]

    missing = CliRunner().invoke(app, [str(config), "--store", str(tmp_path / "empty")])
    assert missing.exit_code == 1 and "no graded rows" in missing.output


def test_mixed_model_falls_back_when_the_boundary_fit_cannot_be_inverted(monkeypatch):
    """Zero task variance makes some platforms' linear algebra raise (seen on Linux CI).
    The fit must degrade to least squares and say so, not report "not estimable"."""
    import numpy as np
    from statsmodels.regression.mixed_linear_model import MixedLM

    def singular(self, *args, **kwargs):
        raise np.linalg.LinAlgError("Singular matrix")

    monkeypatch.setattr(MixedLM, "fit", singular)
    builds = builds_frame(synthetic_rows())
    fit = fit_mixed_model(builds[builds["budget_profile"] == "standard"])
    assert fit.estimable and "task variance is estimated at zero" in fit.note
    assert "format[user_stories vs raw_facts]" in {c["term"] for c in fit.coefficients}
    assert all(c["p_value"] is None for c in fit.coefficients)  # fewer than 10 tasks
