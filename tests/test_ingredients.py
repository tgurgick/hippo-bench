"""The ingredient track (SPEC §3.10): taxonomy, tagger, design, composed format, ablation
and the coefficient tables. No test here calls a live model or needs Docker."""

from __future__ import annotations

import inspect
import json
import random
import re

import pytest
import yaml
from conftest import REPO
from typer.testing import CliRunner

from hippo.analyze import ingredient_report
from hippo.extract.judge import BudgetExceeded
from hippo.ingredients import ablate, composed
from hippo.ingredients.ablate import GateResult, ablate_format, ablate_spec, split_appendix
from hippo.ingredients.composed import render_composed
from hippo.ingredients.design import (
    DEFAULT_GENERATORS,
    DesignError,
    aliases_of,
    build_runs,
    check_design,
    make_design,
)
from hippo.ingredients.tagger import tag_spec
from hippo.ingredients.taxonomy import INGREDIENT_IDS, Taxonomy, load_taxonomy
from hippo.llm.mock import MockLLM
from hippo.store import Store
from hippo.tasks import SpecInputs

FORMATS = REPO / "formats"
TAXONOMY_PATH = REPO / "ingredients" / "taxonomy.yaml"


@pytest.fixture(scope="module")
def taxonomy() -> Taxonomy:
    return load_taxonomy(TAXONOMY_PATH)


# ---------------------------------------------------------------- taxonomy


def test_taxonomy_defines_the_eleven_spec_ingredients(taxonomy):
    assert [i.id for i in taxonomy.ingredients] == list(INGREDIENT_IDS)
    assert len(INGREDIENT_IDS) == 11


def test_taxonomy_rejects_a_missing_ingredient_and_a_bad_pattern():
    raw = yaml.safe_load(TAXONOMY_PATH.read_text())
    with pytest.raises(ValueError, match="exactly the SPEC"):
        Taxonomy.model_validate({**raw, "ingredients": raw["ingredients"][:-1]})
    raw["ingredients"][0]["rules"]["section_headers"] = ["(unclosed"]
    with pytest.raises(ValueError, match="not a valid regular expression"):
        Taxonomy.model_validate(raw)


# ---------------------------------------------------------------- tagger

BARE = """# Parcel tracker

Goals: Couriers always know where a parcel is.

- The `track` command prints the last scan of a parcel.
- An unknown parcel id exits with code 2.
"""

PASSAGES = {
    "goal": "## Goals\n\n- Couriers always know where a parcel is.\n",
    "customer_narrative": (
        "## Customer story\n\nMira runs the evening depot shift at Larkfield Freight and "
        "loses an hour a night phoning drivers.\n"
    ),
    "success_metric": "## Success metrics\n\n- Depot calls to drivers fall to zero.\n",
    "non_goals": "## Non-goals\n\n- Route planning.\n- Billing.\n",
    "priorities": "## P0\n\n- Print the last scan.\n\n## P1\n\n- Show the scan history.\n",
    "acceptance_criteria": (
        "## Acceptance criteria\n\n- [ ] Given a scanned parcel, when `track` runs, then the "
        "last scan is printed.\n"
    ),
    "examples": "## Examples\n\n- `track P-1` gives `P-1 depot 09:14`.\n",
    "rationale": "## Rationale\n\nDrivers cannot answer the phone while driving.\n",
    "open_questions": "## Open questions\n\n- Do returned parcels keep their id?\n",
    "edge_cases": "## Edge cases\n\n- A parcel scanned twice in one minute shows once.\n",
    "alternatives": "## Alternatives considered\n\n- A web page: rejected, no browsers.\n",
}


@pytest.mark.parametrize("ingredient", INGREDIENT_IDS)
def test_tagger_finds_an_ingredient_only_where_it_is_written(taxonomy, ingredient):
    assert tag_spec(BARE, taxonomy).ingredients[ingredient] == 0
    tags = tag_spec(BARE + "\n" + PASSAGES[ingredient], taxonomy)
    assert tags.present() == {i: i == ingredient for i in INGREDIENT_IDS}
    assert 0 < tags.ingredients[ingredient] < 1
    assert tags.decided_by[ingredient] == "rules"


def test_tagger_amount_is_token_share_and_fits_the_grade_row(taxonomy):
    from hippo.grade.schema import SpecRow

    full = BARE + "\n" + "\n".join(PASSAGES.values())
    tags = tag_spec(full, taxonomy)
    assert all(tags.present().values())
    longer = tag_spec(full + "\n## Notes\n\n" + "Filler sentence here. " * 80, taxonomy)
    assert longer.ingredients["examples"] < tags.ingredients["examples"]
    assert SpecRow(ingredients=tags.ingredients).ingredients == tags.ingredients


def test_tagger_ignores_headers_inside_code_fences_and_inline_patterns(taxonomy):
    fenced = BARE + "\n```\n## Non-goals\n- [ ] not a checklist\n```\n"
    tags = tag_spec(fenced, taxonomy)
    assert tags.ingredients["non_goals"] == 0
    assert tags.ingredients["acceptance_criteria"] == 0
    inline = BARE + "\n- [must] Retry a failed scan upload because depots lose signal.\n"
    tags = tag_spec(inline, taxonomy)
    assert tags.ingredients["priorities"] > 0
    assert tags.ingredients["rationale"] > 0


def test_judge_is_asked_only_about_what_rules_cannot_decide(taxonomy):
    fallback = {i.id for i in taxonomy.ingredients if i.judge_fallback}
    assert fallback and fallback != set(INGREDIENT_IDS)
    without = tag_spec(BARE, taxonomy)
    assert {k for k, v in without.decided_by.items() if v == "undecided"} == fallback

    llm = MockLLM()
    tags = tag_spec(BARE, taxonomy, llm, "tagger:first_prose", budget_usd=1.0)
    assert len(llm.requests) == len(fallback)
    assert {k for k, v in tags.decided_by.items() if v == "judge"} == fallback
    assert {k for k, v in tags.present().items() if v} == fallback

    # Rules that already found the ingredient settle it: no call is made for it.
    llm = MockLLM()
    tag_spec(BARE + "\n" + PASSAGES["rationale"], taxonomy, llm, "tagger:absent", budget_usd=1.0)
    assert len(llm.requests) == len(fallback) - 1


def test_judge_presence_needs_a_verbatim_quote_and_respects_the_budget(taxonomy):
    for mode in ("tagger:absent", "tagger:unquoted"):
        tags = tag_spec(BARE, taxonomy, MockLLM(), mode, budget_usd=1.0)
        assert not any(tags.present().values())
    llm = MockLLM()
    with pytest.raises(BudgetExceeded):
        tag_spec(BARE, taxonomy, llm, "tagger:absent", budget_usd=0.0)
    assert llm.requests == []


# ---------------------------------------------------------------- design


def test_design_is_32_runs_resolution_iv_and_deterministic():
    design = make_design()
    assert [r.id for r in design.runs] == [f"c{n:02d}" for n in range(32)]
    assert design.runs[7].format_id == "composed-c07"
    assert all(set(r.toggles) == set(INGREDIENT_IDS) for r in design.runs)
    assert check_design(design.runs, design.factors, design.interactions) == []
    assert make_design() == design
    assert not any(design.runs[0].toggles.values())  # the all-off run, close to raw_facts
    assert all(design.runs[-1].toggles.values())


def test_design_checker_rejects_generators_below_resolution_iv():
    bad = (("F", "AB"), *DEFAULT_GENERATORS[1:])  # F=AB makes the word ABF: resolution III
    runs = build_runs(INGREDIENT_IDS, bad)
    problems = check_design(runs, INGREDIENT_IDS, ())
    assert any("main effect" in p and "aliased with the interaction" in p for p in problems)
    with pytest.raises(DesignError, match="aliased with the interaction"):
        make_design(generators=bad)
    duplicate = (("F", "ABC"), ("G", "ABC"), *DEFAULT_GENERATORS[2:])
    with pytest.raises(DesignError, match="main effects .* are aliased"):
        make_design(generators=duplicate)


def test_named_interactions_are_kept_clear_of_each_other():
    design = make_design()
    confounded = aliases_of(design, ("goal", "examples"))
    assert confounded  # resolution IV always aliases a two-factor interaction with others
    clash = (("goal", "examples"), confounded[0])
    problems = check_design(design.runs, design.factors, clash)
    assert problems and all("interactions of interest" in p for p in problems)
    # make_design reassigns columns rather than accept the clash, or refuses.
    try:
        fixed = make_design(interactions=clash)
    except DesignError:
        return
    assert check_design(fixed.runs, fixed.factors, clash) == []
    assert confounded[0] not in aliases_of(fixed, ("goal", "examples"))


def test_design_rejects_an_unknown_ingredient_in_an_interaction():
    with pytest.raises(DesignError, match="does not name two different ingredients"):
        make_design(interactions=(("goal", "vibes"),))


# ---------------------------------------------------------------- composed

ALL_ON = dict.fromkeys(INGREDIENT_IDS, True)
ALL_OFF = dict.fromkeys(INGREDIENT_IDS, False)
MIXED = {**ALL_OFF, "goal": True, "examples": True, "edge_cases": True, "non_goals": True}


@pytest.mark.parametrize("toggles", [ALL_ON, ALL_OFF, MIXED], ids=["all_on", "all_off", "mixed"])
def test_composed_keeps_every_fact_and_no_goal_implied_statement(toy, taxonomy, toggles):
    text = render_composed(toy.spec_inputs(), toggles, FORMATS)
    for fact in toy.facts:
        if fact.goal_implied:
            assert fact.statement not in text
            assert fact.id not in text
        else:
            assert fact.statement in text  # a toggle is presentation, never information
    for goal in toy.goals:
        assert goal.statement in text
    assert text.rstrip().endswith(toy.interface.strip())
    assert tag_spec(text, taxonomy).present() == toggles


def test_composed_all_off_is_close_to_raw_facts_and_conveys_goals_in_one_line(toy):
    text = render_composed(toy.spec_inputs(), ALL_OFF, FORMATS, interface_policy="omitted")
    lines = [ln for ln in text.splitlines() if ln.strip()]
    assert lines[1].startswith("Goals: ") and all(g.statement in lines[1] for g in toy.goals)
    visible = toy.spec_inputs().facts
    assert [ln for ln in lines if ln.startswith("- ")] == [f"- {f.statement}" for f in visible]
    assert "Example:" not in text and "## Goals" not in text
    assert toy.interface.strip() not in text


def test_composed_tags_match_toggles_on_all_32_configurations(toy, taxonomy):
    for run in make_design().runs:
        text = render_composed(toy.spec_inputs(), run.toggles, FORMATS)
        assert tag_spec(text, taxonomy).present() == run.toggles, run.id


def test_composed_takes_spec_inputs_only_and_needs_every_toggle(toy):
    params = inspect.signature(render_composed).parameters
    assert params["inputs"].annotation in (SpecInputs, "SpecInputs")
    source = inspect.getsource(composed)
    for forbidden in ("reference_dir", "tests_dir", "manifest", "load_task", "facts.jsonl"):
        assert forbidden not in source
    with pytest.raises(ValueError, match="missing"):
        render_composed(toy.spec_inputs(), {"goal": True}, FORMATS)


# ---------------------------------------------------------------- ablation


def _fact_gate(toy):
    """A fake fidelity gate: every stated fact must still be in the text."""

    def gate(text: str) -> GateResult:
        missing = [f.id for f in toy.spec_inputs().facts if f.statement not in text]
        return GateResult(not missing, f"missing facts: {', '.join(missing)}")

    return gate


def _ablate(toy, taxonomy, model, ingredient="edge_cases", **kw):
    llm = MockLLM()
    # Acceptance criteria restate every fact, which would hide a dropped one from the gate.
    parent = render_composed(toy.spec_inputs(), {**ALL_ON, "acceptance_criteria": False}, FORMATS)
    result = ablate_spec(
        parent,
        "composed-x",
        taxonomy.get(ingredient),
        llm,
        model,
        _fact_gate(toy),
        lambda text: tag_spec(text, taxonomy),
        budget_usd=1.0,
        interface=toy.interface,
        **kw,
    )
    return parent, result, llm


def test_ablation_removes_one_ingredient_and_keeps_every_fact(toy, taxonomy):
    parent, variant, llm = _ablate(toy, taxonomy, "ablate:restate")
    assert variant.format_id == "composed-x-no_edge_cases"
    assert (variant.attempts, variant.gate_passed, variant.tags_ok) == (1, True, True)
    assert not variant.fidelity_failed and variant.problems == []
    assert variant.tags["edge_cases"] == 0
    before = tag_spec(parent, taxonomy).present()
    after = tag_spec(variant.text, taxonomy).present()
    assert {k: v for k, v in after.items() if k != "edge_cases"} == {
        k: v for k, v in before.items() if k != "edge_cases"
    }
    for fact in toy.spec_inputs().facts:
        assert fact.statement in variant.text
    assert (
        split_appendix(variant.text, toy.interface)[1] == split_appendix(parent, toy.interface)[1]
    )


def test_ablation_rejects_a_rewrite_that_drops_a_fact(toy, taxonomy):
    _, variant, llm = _ablate(toy, taxonomy, "ablate:drop", max_retries=2)
    assert variant.attempts == 3 and len(llm.requests) == 3
    assert variant.gate_passed is False and variant.fidelity_failed
    assert any("missing facts: F-006" in p for p in variant.problems)


def test_ablation_retries_with_the_gate_feedback(toy, taxonomy):
    _, variant, llm = _ablate(toy, taxonomy, "ablate:drop_then_restate")
    assert variant.attempts == 2 and not variant.fidelity_failed
    retry = llm.requests[1]["messages"]
    assert [m["role"] for m in retry] == ["user", "assistant", "user"]
    assert "missing facts: F-006" in retry[-1]["content"]


def test_ablation_rewriter_sees_only_the_spec_and_the_ingredient(toy, taxonomy):
    _, _, llm = _ablate(toy, taxonomy, "ablate:drop_then_restate")
    seen = json.dumps(llm.requests)
    for fact in toy.facts:
        if fact.goal_implied:
            assert fact.statement not in seen
    # The interface appendix is held out of the rewrite, so it cannot be edited.
    assert "Appendix: interface contract" not in seen
    source = inspect.getsource(ablate)
    for forbidden in ("SpecInputs", "load_task", "facts.jsonl", "goals.json", "tests_dir"):
        assert forbidden not in source


class LeakHuntingJudge:
    """A fidelity judge that reports every goal-implied fact as leaked, quoting the fact's
    own statement back; stated facts are judged by whether the spec carries them."""

    def __init__(self, facts) -> None:
        self.facts = {f.id: f for f in facts}

    def complete(self, *, model, system, messages, tools=None, max_tokens=16000):
        from hippo.llm.mock import make_response

        asked = messages[0]["content"]
        spec = asked.split("</spec>")[0]
        verdicts = []
        for fact_id in re.findall(r'<fact id="([^"]+)">', asked):
            fact = self.facts[fact_id]
            if fact.goal_implied:
                said = {"verdict": "present", "quote": fact.statement, "reason": fact.statement}
            else:
                said = {"verdict": "present" if fact.statement in spec else "absent"}
            verdicts.append({"id": fact_id, **said})
        return make_response("", json.dumps({"verdicts": verdicts}), [], "end_turn")


def test_ablation_feedback_names_stated_facts_and_never_a_goal_implied_one(toy, taxonomy):
    """The gate as the pipeline builds it (``judge_spec`` then ``build_feedback``): its
    feedback reaches the rewriter, so it may restate a stated fact and no other."""
    from hippo.llm.base import Usage
    from hippo.verify import build_feedback, judge_spec

    stated = toy.spec_inputs().facts
    implied = [f for f in toy.facts if f.goal_implied]
    judge = LeakHuntingJudge(toy.facts)

    def gate(candidate: str) -> GateResult:
        report = judge_spec(candidate, stated, implied, judge, "judge", Usage(), 1.0)
        return GateResult(report.gate_passed, build_feedback(report, stated))

    llm = MockLLM()
    parent = render_composed(toy.spec_inputs(), {**ALL_ON, "acceptance_criteria": False}, FORMATS)
    variant = ablate_spec(
        parent,
        "composed-x",
        taxonomy.get("edge_cases"),
        llm,
        "ablate:drop",
        gate,
        lambda text: tag_spec(text, taxonomy),
        budget_usd=1.0,
        max_retries=1,
        interface=toy.interface,
    )
    assert variant.gate_passed is False and len(llm.requests) == 2
    feedback = llm.requests[1]["messages"][-1]["content"]
    dropped = next(f for f in stated if f.id == "F-006")
    assert dropped.statement in feedback  # a stated fact, restated for the rewriter
    seen = json.dumps(llm.requests)
    assert implied
    for fact in implied:
        assert fact.statement not in seen and fact.id not in seen


def test_ablation_flags_a_rewrite_that_leaves_the_ingredient_in(toy, taxonomy):
    class Unchanged:
        def complete(self, *, model, system, messages, tools=None, max_tokens=16000):
            from hippo.llm.mock import make_response

            spec = messages[0]["content"].split("<spec>\n")[1].split("\n</spec>")[0]
            return make_response("", spec, [], "end_turn")

    parent = render_composed(toy.spec_inputs(), ALL_ON, FORMATS)
    gate_calls: list[str] = []

    def gate(text: str) -> GateResult:
        gate_calls.append(text)
        return GateResult(True)

    variant = ablate_spec(
        parent,
        "composed-c31",
        taxonomy.get("examples"),
        Unchanged(),
        "any",
        gate,
        lambda text: tag_spec(text, taxonomy),
        budget_usd=1.0,
        max_retries=1,
    )
    assert variant.attempts == 2 and not variant.tags_ok and variant.fidelity_failed
    assert "still present" in variant.problems[0]
    assert gate_calls == []  # the paid gate is not spent on a variant the tagger rejects


def test_ablate_format_stores_variants_skips_absent_ones_and_resumes(toy, taxonomy, tmp_path):
    store = Store(tmp_path)
    parent = render_composed(toy.spec_inputs(), {**ALL_ON, "alternatives": False}, FORMATS)
    args = (store, parent, "composed-x", taxonomy)
    kw = {
        "budget_usd": 1.0,
        "ingredients": ["edge_cases", "non_goals", "alternatives"],
        "interface": toy.interface,
    }
    llm = MockLLM()
    first = ablate_format(*args, llm, "ablate:restate", _fact_gate(toy), "fake-gate", **kw)
    assert [v.format_id for v in first] == ["composed-x-no_edge_cases", "composed-x-no_non_goals"]
    assert not any(v.fidelity_failed for v in first)
    for v in first:
        assert (tmp_path / "ablate").is_dir() and v.artifact_dir.startswith(str(tmp_path))
        assert open(f"{v.artifact_dir}/spec.md").read() == v.text
    again = MockLLM()
    second = ablate_format(*args, again, "ablate:restate", _fact_gate(toy), "fake-gate", **kw)
    assert again.requests == []
    assert [(v.format_id, v.text, v.tags) for v in second] == [
        (v.format_id, v.text, v.tags) for v in first
    ]
    with pytest.raises(BudgetExceeded):
        ablate_format(
            *args,
            MockLLM(),
            "ablate:restate",
            _fact_gate(toy),
            "other-gate",
            **{**kw, "budget_usd": 0.0},
        )


def test_ablation_without_a_gate_is_a_flagged_draft(toy, taxonomy):
    parent = render_composed(toy.spec_inputs(), ALL_ON, FORMATS)
    variant = ablate_spec(
        parent,
        "composed-c31",
        taxonomy.get("edge_cases"),
        MockLLM(),
        "ablate:restate",
        None,
        lambda text: tag_spec(text, taxonomy),
        budget_usd=1.0,
    )
    assert variant.tags_ok and variant.gate_passed is None and variant.fidelity_failed


# ---------------------------------------------------------------- analysis


def _row(task, fmt, seed, toggles, must, implied, **extra):
    return {
        "run_id": f"{task}-{fmt}-{seed}",
        "task": task,
        "format": fmt,
        "builder": "bare",
        "model": "mock",
        "seed": seed,
        "condition": "clean",
        "budget_profile": "standard",
        "tests": {},  # a build: a row without it is a spec that was scored and never built
        "facts": {"must": {"pass_rate": must}},
        "goal_implied": {"pass_rate": implied},
        "usage": {"turns": 10 + seed, "output_tokens": 1000, "cost_usd": 0.0},
        "spec": {
            "tokens": 400 + 60 * sum(toggles.values()),
            "ingredients": {k: (0.1 if v else 0.0) for k, v in toggles.items()},
        },
        **extra,
    }


def _planted_rows(tasks=8):
    """examples lifts must-fact pass rate by 0.25; goal lifts goal-implied by 0.30."""
    rng = random.Random(7)
    rows = []
    for t in range(tasks):
        task_effect = rng.uniform(-0.1, 0.1)
        for run in make_design().runs:
            must = 0.4 + task_effect + 0.25 * run.toggles["examples"] + rng.gauss(0, 0.02)
            implied = 0.2 + task_effect + 0.30 * run.toggles["goal"] + rng.gauss(0, 0.02)
            rows.append(_row(f"task{t}", run.format_id, 0, run.toggles, must, implied))
    return rows


def test_coefficient_table_recovers_a_planted_effect_per_family(tmp_path):
    rows = _planted_rows()
    quality = ingredient_report.fit_mixed_model(
        ingredient_report.observations(rows, ingredient_report.MEASURES[0])
    )
    coef = {t["term"]: t["coef"] for t in quality.terms}
    assert quality.reason == "" and quality.tasks == 8 and quality.n == 256
    assert coef["examples"] == pytest.approx(0.25, abs=0.03)
    assert all(abs(v) < 0.05 for k, v in coef.items() if k in INGREDIENT_IDS and k != "examples")

    clarity = ingredient_report.fit_mixed_model(
        ingredient_report.observations(rows, ingredient_report.MEASURES[1])
    )
    coef = {t["term"]: t["coef"] for t in clarity.terms}
    assert coef["goal"] == pytest.approx(0.30, abs=0.03)
    assert abs(coef["examples"]) < 0.05  # families are fitted apart, never pooled

    sections = ingredient_report.sections(rows, tmp_path)
    titles = [t for t, _ in sections]
    assert titles == [f"Ingredient coefficients: {f} (clean)" for f in ingredient_report.FAMILIES]
    assert len(ingredient_report.FAMILIES) == 6
    body = dict(sections)
    assert "| examples | +0.2" in body["Ingredient coefficients: Quality (clean)"]
    assert "No significance tests: 8 tasks" in body["Ingredient coefficients: Quality (clean)"]
    assert "Not estimable" in body["Ingredient coefficients: Changeability (clean)"]
    csv = (tmp_path / "ingredient_coefficients.csv").read_text()
    assert csv.splitlines()[0].startswith("condition,family,measure") and not csv.splitlines()[
        0
    ].endswith(",p")


def test_conditions_are_reported_apart_and_p_values_need_ten_tasks(tmp_path):
    rows = _planted_rows(tasks=10)
    hippo = [{**r, "condition": "hippo", "level": "L1"} for r in rows[:64]]
    sections = dict(ingredient_report.sections(rows + hippo, tmp_path))
    assert "p (uncorrected)" in sections["Ingredient coefficients: Quality (clean)"]
    assert "(64 observations, 2 tasks)" in sections["Ingredient coefficients: Quality (hippo_L1)"]


def test_analysis_says_not_estimable_instead_of_raising(tmp_path):
    one = [_row("t0", "composed-c00", 0, ALL_OFF, 0.5, 0.5)]
    two_tasks = one + [_row("t1", "composed-c31", 0, ALL_ON, 0.9, 0.5)]
    for rows in (one, two_tasks):
        for title, text in ingredient_report.sections(rows, tmp_path):
            assert title.startswith("Ingredient coefficients") and "Not estimable" in text
    assert ingredient_report.sections([], tmp_path)[0][0] == "Ingredients"
    # Every ingredient toggled together: aliased columns are dropped and named, not fatal.
    rows = [
        _row(
            f"t{t}",
            f"composed-c{31 * on:02d}",
            s,
            ALL_ON if on else ALL_OFF,
            0.5 + 0.2 * on + 0.01 * s + 0.02 * t,
            0.5,
        )
        for t in range(4)
        for on in (0, 1)
        for s in range(3)
    ]
    fit = ingredient_report.fit_mixed_model(
        ingredient_report.observations(rows, ingredient_report.MEASURES[0])
    )
    assert [t["term"] for t in fit.terms] == ["goal"] and len(fit.dropped) == 11


def test_ablation_deltas_are_variant_minus_parent_per_family(tmp_path):
    on = {**ALL_OFF, "examples": True, "goal": True}
    rows = []
    for t in range(3):
        for seed in range(2):
            rows.append(_row(f"t{t}", "classic_prd", seed, on, 0.8, 0.5))
            rows.append(
                _row(f"t{t}", "classic_prd-no_examples", seed, {**on, "examples": False}, 0.6, 0.5)
            )
    deltas = ingredient_report.ablation_deltas(rows, ingredient_report.MEASURES[0])
    assert len(deltas) == 1
    d = deltas[0]
    assert (d["variant"], d["parent"], d["ingredient"]) == (
        "classic_prd-no_examples",
        "classic_prd",
        "examples",
    )
    assert d["delta"] == pytest.approx(-0.2) and (d["pairs"], d["tasks"]) == (3, 3)
    sections = dict(ingredient_report.sections(rows, tmp_path))
    assert "| classic_prd-no_examples | -0.2000 |" in sections["Ablation deltas: Quality (clean)"]
    assert "+0.0000" in sections["Ablation deltas: Goal clarity (clean)"]
    assert (tmp_path / "ablation_deltas.csv").exists()


def test_swirl_is_normalized_and_needs_five_seeds():
    same = [{"a": "pass", "b": "fail"}] * 5
    assert ingredient_report.seed_divergence(same) == 0
    assert ingredient_report.seed_divergence([{"a": "pass"}] * 5) is None  # p == 1
    split = [{"a": "pass", "b": "fail"}, {"a": "fail", "b": "pass"}]
    assert ingredient_report.seed_divergence(split) == pytest.approx(2.0)
    swirl = next(m for m in ingredient_report.MEASURES if m.family == "Swirl")
    cell = [
        _row("t0", "composed-c00", s, ALL_OFF, 0.5, 0.5, test_results=split[s % 2])
        for s in range(5)
    ]
    assert len(ingredient_report.observations(cell, swirl)) == 1
    assert ingredient_report.observations(cell[:4], swirl) == []


# ---------------------------------------------------------------- command line


def test_cli_design_tag_and_estimate(tmp_path, monkeypatch):
    from hippo.cli import app

    monkeypatch.chdir(REPO)
    runner = CliRunner()
    out = runner.invoke(app, ["ingredients", "design"])
    assert out.exit_code == 0, out.output
    design = json.loads(out.output)
    assert len(design["runs"]) == 32 and design["runs"][0]["format"] == "composed-c00"
    assert design["interactions_of_interest"][0]["interaction"] == ["goal", "examples"]

    spec = tmp_path / "spec.md"
    spec.write_text(BARE + "\n" + PASSAGES["non_goals"])
    out = runner.invoke(app, ["ingredients", "tag", str(spec)])
    assert out.exit_code == 0, out.output
    assert json.loads(out.output)["ingredients"]["non_goals"] > 0

    paid = ["--provider", "anthropic", "--model", "claude-haiku-5-5", "--estimate"]
    out = runner.invoke(app, ["ingredients", "tag", str(spec), *paid])
    assert out.exit_code == 0 and "worst-case cost $0.0" in out.output
    out = runner.invoke(app, ["ingredients", "ablate", str(spec), "--format", "x", *paid])
    assert out.exit_code == 0 and "worst-case cost $" in out.output
    unpriced = ["--provider", "anthropic", "--model", "claude-unpriced-1", "--estimate"]
    out = runner.invoke(app, ["ingredients", "ablate", str(spec), "--format", "x", *unpriced])
    assert out.exit_code != 0 and isinstance(out.exception, KeyError)

    out = runner.invoke(
        app,
        ["ingredients", "ablate", str(spec), "--format", "x", "--provider", "mock"]
        + ["--model", "ablate:restate", "--store", str(tmp_path / "store")],
    )
    assert out.exit_code == 0, out.output
    assert "x-no_non_goals: 1 attempt(s), tagger: ok" in out.output
    assert "fidelity gate not run" in out.output


def test_estimates_scale_with_calls_and_are_zero_for_the_mock(taxonomy):
    from hippo.commands.ingredients import estimate_ablate_usd, estimate_tag_usd
    from hippo.config import ModelRef

    paid = ModelRef(provider="anthropic", model="claude-sonnet-5-5")
    mock = ModelRef(provider="mock", model="ablate:restate")
    assert estimate_tag_usd(paid, taxonomy, 2000) > 0
    assert estimate_ablate_usd(paid, 2000, 11, 3) > estimate_ablate_usd(paid, 2000, 11, 0) > 0
    assert estimate_ablate_usd(mock, 2000, 11, 3) == estimate_tag_usd(mock, taxonomy, 2000) == 0
