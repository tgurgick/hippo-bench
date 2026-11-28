"""M5: budget profiles, tight-budget calibration, the headroom check and the estimate."""

import pytest
from typer.testing import CliRunner

from hippo.budgets import (
    PlannedBuild,
    calibrate,
    estimate_cost,
    headroom_flag,
    history_rows,
    load_calibration,
    resolve_budget,
    write_calibration,
)
from hippo.builders.bare import run_bare_build
from hippo.config import Budget, dump_config
from hippo.grade.grader import fact_scores, grade_workspace
from hippo.llm.mock import MockLLM
from hippo.pipeline import plan, run_experiment
from hippo.sandbox.local import LocalSandbox
from hippo.store import Store


def row(task="t1", fmt="raw_facts", turns=10, must=0.6, profile="standard", cost=0.0, model="m"):
    return {
        "task": task,
        "format": fmt,
        "model": model,
        "budget_profile": profile,
        "usage": {"turns": turns, "cost_usd": cost},
        "facts": {"must": {"pass_rate": must}},
    }


def test_calibration_takes_a_fraction_of_the_median_raw_facts_turns():
    rows = [
        row(turns=4),
        row(turns=6),
        row(turns=20),
        row(fmt="classic_prd", turns=80),  # other formats do not calibrate
        row(profile="tight", turns=1),  # nor do tight builds
        row(task="t2", turns=1),
    ]
    cals = calibrate(rows, 0.4)
    assert (cals["t1"].builds, cals["t1"].median_turns, cals["t1"].tight_max_turns) == (3, 6, 2)
    assert cals["t2"].tight_max_turns == 1  # never below one turn
    assert calibrate(rows, 1.0)["t1"].tight_max_turns == 6


def test_headroom_check_flags_floor_and_ceiling():
    assert [headroom_flag(r) for r in (0.39, 0.4, 0.65, 0.9, 0.91, None)] == [
        "floor",
        "ok",
        "ok",
        "ok",
        "ceiling",
        "unknown",
    ]
    cals = calibrate([row(must=0.2), row(must=0.3), row(task="t2", must=1.0)], 0.4)
    assert (cals["t1"].must_pass_rate, cals["t1"].headroom) == (0.25, "floor")
    assert cals["t2"].headroom == "ceiling"


def test_resolve_budget_per_profile(toy_config, tmp_path):
    store = Store(tmp_path)
    assert resolve_budget(toy_config, "standard", "t1") == toy_config.budget
    with pytest.raises(LookupError, match="hippo calibrate"):
        resolve_budget(toy_config, "tight", "t1", store)

    write_calibration(store, toy_config, [row(turns=5), row(turns=5)])
    assert load_calibration(store, toy_config, "t1").median_turns == 5
    tight = resolve_budget(toy_config, "tight", "t1", store)
    assert tight == toy_config.budget.model_copy(update={"max_turns": 2})

    fixed = toy_config.model_copy(
        update={"tight": toy_config.tight.model_copy(update={"max_turns": 3})}
    )
    assert resolve_budget(fixed, "tight", "never-calibrated").max_turns == 3
    # A calibration belongs to the standard budget it was measured under.
    other = toy_config.model_copy(update={"budget": Budget(max_turns=50)})
    assert load_calibration(store, other, "t1") is None


def test_calibrate_command_then_both_budgets_complete_the_toy_build(toy, toy_config, tmp_path):
    from hippo.cli import app

    store = Store(tmp_path / "artifacts")
    config_path = tmp_path / "toy.yaml"
    config_path.write_text(dump_config(toy_config))
    runner = CliRunner()
    args = ["calibrate", str(config_path), "--store", str(store.root)]
    assert runner.invoke(app, args).exit_code == 1  # no finished pass yet

    run_experiment(toy_config, store, echo=lambda _: None)
    out = runner.invoke(app, args)
    assert out.exit_code == 0, out.output
    # Both scripted builders meet every must-fact, so the toy task has no headroom.
    assert "FLAG  toy_ordex: headroom ceiling" in out.output
    cal = load_calibration(store, toy_config, toy.id)
    assert (cal.builds, cal.median_turns, cal.tight_max_turns) == (2, 3, 1)

    for profile, expected in (("standard", ("done", 3)), ("tight", ("budget_turns", 1))):
        budget = resolve_budget(toy_config, profile, toy.id, store)
        run_dir = tmp_path / profile
        run_dir.mkdir()
        sandbox, grader = LocalSandbox(), LocalSandbox()
        try:
            result = run_bare_build(
                spec_text="# Specification\n",
                sandbox=sandbox,
                llm=MockLLM(),
                model=f"script:{toy.reference_dir}",
                budget=budget,
                run_dir=run_dir,
            )
            scores = fact_scores(toy, grade_workspace(toy, run_dir / "workspace", grader))
        finally:
            sandbox.close()
            grader.close()
        assert (result.exit_reason, result.turns) == expected
        assert f"at most {budget.max_turns} turns" in (run_dir / "transcript.jsonl").read_text()
        assert scores["facts"]["must"]["pass_rate"] == 1.0  # one turn is enough for one file


class Priced(MockLLM):
    def complete(self, **kwargs):
        resp = super().complete(**kwargs)
        if kwargs.get("tools"):
            resp.usage.cost_usd = 0.01
        return resp


def planned(cfg):
    return [
        PlannedBuild(c.task.id, c.format, c.builder.model, "standard", cfg.budget.max_cost_usd)
        for c in plan(cfg)
    ]


def test_estimate_from_history_is_within_30_percent_of_the_toy_run(toy_config, tmp_path):
    store = Store(tmp_path)
    cold = estimate_cost(planned(toy_config), history_rows(store, toy_config.name))
    assert (cold.builds, cold.from_history) == (4, 0)
    assert cold.expected_usd == pytest.approx(0.4 * cold.worst_case_usd)

    run_experiment(toy_config, store, llm_factory=lambda _: Priced(), echo=lambda _: None)
    est = estimate_cost(planned(toy_config), history_rows(store, toy_config.name))
    rows = run_experiment(
        toy_config, store, pass_label="p2", llm_factory=lambda _: Priced(), echo=lambda _: None
    )
    actual = sum(r["usage"]["cost_usd"] for r in rows)
    assert actual > 0 and est.from_history == 4
    assert abs(est.expected_usd - actual) <= 0.3 * actual


def test_estimate_falls_back_to_broader_matches_and_respects_the_cap():
    history = [row(cost=2.0), row(cost=4.0), row(task="t2", cost=9.0, model="other")]
    builds = [
        PlannedBuild("t1", "classic_prd", "m", "standard", 8.0),  # same task and model: 3.0
        PlannedBuild("t9", "raw_facts", "m", "standard", 2.5),  # same model, capped: 2.5
        PlannedBuild("t1", "raw_facts", "m", "tight", 8.0),  # no tight history: 0.4 * 8
        PlannedBuild("t1", "raw_facts", "free", "standard", 0.0),
    ]
    est = estimate_cost(builds, history)
    assert est.expected_usd == pytest.approx(3.0 + 2.5 + 3.2)
    assert (est.worst_case_usd, est.from_history) == (18.5, 2)


def test_provider_failure_propagates_so_the_run_is_not_stored(toy, tmp_path):
    class Down(MockLLM):
        def complete(self, **kwargs):
            raise ConnectionError("rate limited")

    sandbox = LocalSandbox()
    try:
        with pytest.raises(ConnectionError):
            run_bare_build(
                spec_text="# Specification\n",
                sandbox=sandbox,
                llm=Down(),
                model=f"script:{toy.reference_dir}",
                budget=Budget(max_turns=3),
                run_dir=tmp_path,
            )
    finally:
        sandbox.close()
    assert not (tmp_path / "usage.json").exists()
