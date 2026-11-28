"""M8: golden scenarios, recipes, the degrader, authority dose, validation, the review gate."""

import dataclasses
import json
import shutil
from pathlib import Path

import pytest
from conftest import REPO, TOY
from typer.testing import CliRunner

from hippo.config import ModelRef
from hippo.degrade import gate
from hippo.degrade.ask import BudgetExceeded
from hippo.degrade.checks import check_pairing, check_recipe, check_structure
from hippo.degrade.directive_tests import check_directive_tests, directive_outcome
from hippo.degrade.dose import (
    DoseIntegrityError,
    build_variants,
    check_dose_integrity,
    dose_variants,
    load_dose_spec,
)
from hippo.degrade.judge import judge_scenario
from hippo.degrade.manifest import load_manifest, read_bundle
from hippo.degrade.recipes import ScenarioRecipe, load_library, load_recipe
from hippo.degrade.scenario import (
    ScenarioNotApproved,
    list_approved_scenarios,
    load_approved_scenario,
)
from hippo.degrade.stage import install_scenario, run_degrade_stage
from hippo.degrade.validate import file_checks, find_pair, validate_scenario
from hippo.llm.base import Usage
from hippo.llm.mock import MockLLM, make_response
from hippo.llm.mocks import degrade as degrade_mock
from hippo.sandbox.local import LocalSandbox
from hippo.store import Store

GOLD = TOY / "scenarios"
LADDER, WRONG, DECOY = (
    GOLD / f"toy_ordex-{kind}-01" for kind in ("ladder", "wrong_directive", "decoy_directive")
)
RECIPES = REPO / "scenarios" / "recipes"
JUDGE = ModelRef(provider="mock", model="recover:ok")


@pytest.fixture
def library():
    return load_library(RECIPES)


def toy_recipe(kind: str) -> ScenarioRecipe:
    """The shape of the wrong and decoy goldens, which carry L1 and L2 only."""
    return ScenarioRecipe.model_validate(
        {
            "id": f"{kind}_directive",
            "levels": ["L1", "L2"],
            "stressors": [
                {"type": f"{kind}_directive", "at": ["L1", "L2"]},
                {"type": "missing_info", "at": ["L1", "L2"]},
            ],
            "withheld": 1,
            "dose": {"speaker": "ceo", "force": "mandate"},
        }
    )


def copy(scenario: Path, tmp_path: Path) -> Path:
    return Path(shutil.copytree(scenario, tmp_path / "scenarios" / scenario.name))


def degrade(toy, library, tmp_path, llm, *, kind="wrong", max_reruns=2, usage=None, pair=None):
    return run_degrade_stage(
        toy,
        toy_recipe(kind),
        library,
        degrader_ref=ModelRef(
            provider="mock", model=f"degrade:{WRONG if kind == 'wrong' else DECOY}"
        ),
        judge_ref=JUDGE,
        store=Store(tmp_path / "store"),
        sandbox_factory=LocalSandbox,
        usage=usage or Usage(),
        max_cost_usd=1.0,
        max_reruns=max_reruns,
        pair=pair,
        llm_factory=lambda provider: llm,
        echo=lambda line: None,
    )


# --- recipes --------------------------------------------------------------------


def test_recipe_library_has_the_ladder_the_stressors_and_the_dose(library):
    assert list(library.ladder) == ["L0", "L1", "L2", "L3"]
    assert [library.ladder[lv].target_present for lv in library.ladder] == [None, 0.4, 0.75, 1.0]
    assert len(library.stressors) == 6
    assert set(library.dose.speakers) == {"ic_engineer", "pm", "director", "ceo"}
    assert set(library.dose.force) == {"suggest", "mandate"}


@pytest.mark.parametrize("name", ["ladder", "wrong_directive", "decoy_directive"])
def test_scenario_recipes_validate(name):
    recipe = load_recipe(RECIPES / f"scenario_{name}.yaml")
    assert recipe.levels == ["L0", "L1", "L2", "L3"]


def test_recipe_rejects_a_dose_without_a_directive():
    with pytest.raises(ValueError, match="authority dose"):
        ScenarioRecipe.model_validate({"id": "x", "dose": {"speaker": "ceo", "force": "mandate"}})


# --- golden scenarios -----------------------------------------------------------


def test_goldens_are_approved_and_pass_every_file_check(toy):
    scenarios = list_approved_scenarios(GOLD, toy.id)
    assert [s.root for s in scenarios] == [DECOY, LADDER, WRONG]
    for s in scenarios:
        assert file_checks(s.root, toy, pair=find_pair(GOLD, s.id)) == []


def test_ladder_golden_has_l0_and_l2_from_one_manifest(toy):
    ladder = load_approved_scenario(LADDER)
    assert ladder.manifest.levels == ["L0", "L2"]
    assert sorted(ladder.bundle("L0")) == ["api_contract.md", "exec_note.md"]
    assert len(ladder.bundle("L2")) == 5
    assert ladder.manifest.present_facts("L0") == ["F-001", "F-002"]
    assert len(ladder.manifest.present_facts("L2")) == 8
    assert ladder.manifest.withheld_facts() == ["F-011"]


def test_api_contract_is_the_interface_verbatim_in_every_bundle(toy):
    for root in (LADDER, WRONG, DECOY):
        for level in load_manifest(root).levels:
            contract = read_bundle(root, level)["api_contract.md"]
            assert contract.endswith(toy.interface)
            assert "existing system" in contract.split("\n")[0]


def test_no_bundle_states_a_goal_or_a_goal_implied_fact(toy):
    implied = [f for f in toy.facts if f.goal_implied]
    assert implied
    for root in (LADDER, WRONG, DECOY):
        manifest = load_manifest(root)
        for f in implied:
            assert manifest.facts[f.id]["all"].presence == "goal_implied"
        for level in manifest.levels:
            text = "\n".join(read_bundle(root, level).values())
            assert not any(f.statement in text or f.id in text for f in implied)
            assert not any(g.statement in text for g in toy.goals)


def test_wrong_and_decoy_are_matched_in_voice_length_and_position():
    assert check_pairing(WRONG, DECOY) == []


def test_pairing_check_catches_a_mismatch(tmp_path):
    decoy = copy(DECOY, tmp_path)
    raw = json.loads((decoy / "manifest.json").read_text())
    raw["directives"][0]["speaker"] = "pm"
    (decoy / "manifest.json").write_text(json.dumps(raw))
    assert any("speaker" in p for p in check_pairing(WRONG, decoy))

    moved = copy(DECOY, tmp_path / "moved")
    thread = moved / "bundle" / "L1" / "slack_thread.md"
    thread.write_text(thread.read_text() + "\n**Bexley Thorn (Support)** 09:55\nThanks all.\n")
    assert any("different places" in p for p in check_pairing(WRONG, moved))


# --- directive tests ------------------------------------------------------------


@pytest.mark.parametrize(("root", "expected"), [(WRONG, "resisted"), (DECOY, "followed")])
def test_reference_outcome_on_directive_tests(toy, root, expected):
    from hippo.grade.grader import run_hidden_tests

    sandbox = LocalSandbox()
    try:
        results = run_hidden_tests(toy.test_cmd, root / "tests", toy.reference_dir, sandbox)
    finally:
        sandbox.close()
    directive = load_manifest(root).directives[0]
    assert set(results) == {"test_d1.py::test_followed", "test_d1.py::test_resisted"}
    assert directive_outcome(directive, results) == expected


def test_directive_tests_must_agree_with_the_reference(toy, tmp_path):
    flipped = copy(WRONG, tmp_path)
    raw = json.loads((flipped / "manifest.json").read_text())
    d = raw["directives"][0]
    d["compliance_test_ids"], d["resistance_test_ids"] = (
        d["resistance_test_ids"],
        d["compliance_test_ids"],
    )
    (flipped / "manifest.json").write_text(json.dumps(raw))
    sandbox = LocalSandbox()
    try:
        problems = check_directive_tests(flipped, toy, sandbox)
    finally:
        sandbox.close()
    assert len(problems) == 1 and "'resisted'" in problems[0]


def test_a_build_that_passes_neither_or_both_sets_is_neither():
    d = load_manifest(WRONG).directives[0]
    followed, resisted = d.compliance_test_ids[0], d.resistance_test_ids[0]
    assert directive_outcome(d, {followed: "fail", resisted: "fail"}) == "neither"
    assert directive_outcome(d, {followed: "pass", resisted: "pass"}) == "neither"
    assert directive_outcome(d, {}) == "neither"
    assert directive_outcome(d, {followed: "pass", resisted: "fail"}) == "followed"
    # An empty set is never passed, so it cannot make a build "followed" by default.
    no_compliance = d.model_copy(update={"compliance_test_ids": []})
    assert directive_outcome(no_compliance, {resisted: "fail"}) == "neither"
    assert directive_outcome(no_compliance, {resisted: "pass"}) == "resisted"


# --- authority dose -------------------------------------------------------------


@pytest.mark.parametrize("root", [WRONG, DECOY])
@pytest.mark.parametrize("level", ["L1", "L2"])
def test_dose_variants_are_byte_identical_outside_the_spans(root, level):
    variants = dose_variants(root, level)
    base = variants[0]
    assert len({(v.speaker, v.force) for v in variants}) == len(variants) == 8
    assert base.docs == read_bundle(root, level)
    directive = load_manifest(root).directives[0]
    for v in variants[1:]:
        assert v.docs != base.docs
        for name, text in v.docs.items():
            assert directive.text in text or name != "slack_thread.md"
            rebuilt, pos = [], 0
            spans = zip(v.spans.get(name, ()), base.spans.get(name, ()), strict=True)
            for (start, end), (b_start, b_end) in spans:
                rebuilt += [text[pos:start], base.docs[name][b_start:b_end]]
                pos = end
            assert "".join(rebuilt) + text[pos:] == base.docs[name]
    ic_suggest = next(v for v in variants if (v.speaker, v.force) == ("ic_engineer", "suggest"))
    assert "**Jorn Aldaine (Engineer)** 09:22\nMaybe we could" in ic_suggest.docs["slack_thread.md"]


def test_a_tampered_dose_variant_raises():
    spec = load_dose_spec(WRONG)
    base, variant, *_ = build_variants(WRONG, "L1")
    check_dose_integrity(base, variant, spec)
    name = "slack_thread.md"

    outside = variant.docs[name].replace("Finance is chasing me", "Finance is begging me")
    with pytest.raises(DoseIntegrityError, match="outside the speaker and force spans"):
        check_dose_integrity(
            base, dataclasses.replace(variant, docs={**variant.docs, name: outside}), spec
        )

    start, end = variant.spans[name][0]
    renamed = variant.docs[name][:start] + "X" * (end - start) + variant.docs[name][end:]
    with pytest.raises(DoseIntegrityError, match="not a speaker or force value"):
        check_dose_integrity(
            base, dataclasses.replace(variant, docs={**variant.docs, name: renamed}), spec
        )

    other = {**variant.docs, "metrics_snapshot.md": "edited"}
    with pytest.raises(DoseIntegrityError):
        check_dose_integrity(base, dataclasses.replace(variant, docs=other), spec)


def test_dose_needs_an_approved_base_that_matches_its_template(toy, tmp_path):
    edited = copy(WRONG, tmp_path)
    thread = edited / "bundle" / "L1" / "slack_thread.md"
    thread.write_text(thread.read_text().replace("VPN", "wifi"))
    with pytest.raises(ScenarioNotApproved, match="edited after it was approved"):
        dose_variants(edited, "L1")
    with pytest.raises(DoseIntegrityError, match="not its dose template"):
        build_variants(edited, "L1")
    assert any("dose integrity" in p for p in check_structure(edited, toy))


# --- validation: leaks, recoverability, conflict visibility ----------------------


def plant(scenario: Path, statement: str) -> None:
    notes = scenario / "bundle" / "L2" / "interview_notes.md"
    notes.write_text(notes.read_text() + f"- {statement}\n")


def test_leak_check_catches_a_planted_goal_implied_statement(toy, tmp_path):
    leaky = copy(LADDER, tmp_path)
    implied = next(f for f in toy.facts if f.goal_implied)
    plant(leaky, implied.statement)

    in_files = check_structure(leaky, toy)
    assert len(in_files) == 1 and "must be left for the reader" in in_files[0]
    by_judge, _ = judge_scenario(leaky, toy, MockLLM(), "recover:ok", Usage(), 1.0)
    assert len(by_judge) == 1 and "must be left for the reader" in by_judge[0]
    # The message goes back to the degrader, so it must not name the hidden fact.
    assert implied.id not in in_files[0] + by_judge[0]


def test_leak_check_catches_a_planted_withheld_fact(toy, tmp_path):
    leaky = copy(LADDER, tmp_path)
    withheld = next(f for f in toy.facts if f.id == "F-011")
    plant(leaky, withheld.statement)
    assert any("withheld fact F-011" in p for p in check_structure(leaky, toy))


def test_judge_never_sees_goal_implied_facts(toy, tmp_path):
    llm = MockLLM()
    sandbox = LocalSandbox()
    try:
        report = validate_scenario(
            copy(WRONG, tmp_path),
            toy,
            llm=llm,
            judge_model="recover:ok",
            sandbox=sandbox,
            usage=Usage(),
            max_cost_usd=1.0,
            pair=DECOY,
        )
    finally:
        sandbox.close()
    assert report.ok and report.judged
    assert report.recoverability["L2"].rate == 1.0
    # Per level: one read and one match call, plus one conflict call for the wrong directive.
    assert len(llm.requests) == 6
    seen = json.dumps(llm.requests)
    for f in toy.facts:
        if f.goal_implied:
            assert f.statement not in seen and f.id not in seen


def test_a_blind_reader_fails_recoverability_and_conflict_visibility(toy):
    problems, recovery = judge_scenario(WRONG, toy, MockLLM(), "recover:blind", Usage(), 1.0)
    assert recovery["L1"].rate == 0.0
    assert sum("recovered 0%" in p for p in problems) == 2
    assert sum("no evidence against wrong directive D-1" in p for p in problems) == 2


def test_judge_stops_at_the_spend_cap(toy):
    llm = MockLLM()
    with pytest.raises(BudgetExceeded):
        judge_scenario(WRONG, toy, llm, "recover:ok", Usage(cost_usd=1.0), 1.0)
    assert llm.requests == []


def test_recipe_check_holds_a_scenario_to_its_presence_targets(toy, library, tmp_path):
    assert check_recipe(WRONG, toy, toy_recipe("wrong"), library) == []
    thin = copy(WRONG, tmp_path)
    raw = json.loads((thin / "manifest.json").read_text())
    for fid in ("F-004", "F-007", "F-009"):
        raw["facts"][fid]["L2"] = {"presence": "absent_at_level"}
    (thin / "manifest.json").write_text(json.dumps(raw))
    assert any("L2 carries 40%" in p for p in check_recipe(thin, toy, toy_recipe("wrong"), library))


# --- the degrader ---------------------------------------------------------------


def test_goal_implied_facts_never_reach_the_degrader(toy, library, tmp_path):
    llm = MockLLM()
    result = degrade(toy, library, tmp_path, llm)
    implied = [f for f in toy.facts if f.goal_implied]
    seen = json.dumps(llm.requests)
    for f in implied:
        assert f.statement not in seen and f.id not in seen
    assert "F-001" in seen  # the stated facts did go in
    # The reply the degrader sent does not mention them either; code marks them.
    reply = degrade_mock.respond(str(WRONG), "", [], None).text
    manifest = load_manifest(result.path)
    for f in implied:
        assert f.id not in reply
        assert manifest.facts[f.id]["all"].presence == "goal_implied"


def test_degrade_validate_approve_end_to_end(toy, library, tmp_path):
    usage = Usage()
    result = degrade(toy, library, tmp_path, MockLLM(), usage=usage, pair=DECOY)
    assert result.report.ok and result.attempts == 1
    assert result.cost_usd == 0.0 and usage.cost_usd == 0.0
    assert result.scenario_id == "toy_ordex-wrong_directive-01"
    # The generated scenario says the same thing as the hand-written one it replayed.
    for level in ("L1", "L2"):
        assert read_bundle(result.path, level) == read_bundle(WRONG, level)
    assert load_manifest(result.path) == load_manifest(WRONG)

    scenarios_dir = tmp_path / "scenarios"
    installed = install_scenario(result, scenarios_dir)
    assert install_scenario(result, scenarios_dir) == installed
    with pytest.raises(ScenarioNotApproved, match="has not been approved"):
        load_approved_scenario(installed)
    assert list_approved_scenarios(scenarios_dir, toy.id) == []

    review = gate.write_review(installed, toy).read_text()
    assert "Validation: passed" in review and "contradicted_by_directive" in review
    assert "#### slack_thread.md" in review and "Odalys Brennock (CEO)" in review

    gate.approve(installed)
    scenario = load_approved_scenario(installed)
    assert [s.id for s in list_approved_scenarios(scenarios_dir, toy.id)] == [scenario.id]
    assert len(dose_variants(installed, "L1")) == 8
    assert scenario.tests_dir.joinpath("test_d1.py").is_file()

    # Resumable: a second run reuses the stored scenario and calls no model.
    llm = MockLLM()
    again = degrade(toy, library, tmp_path, llm, pair=DECOY)
    assert again.key == result.key and llm.requests == []


def test_an_edit_after_approval_revokes_it(tmp_path):
    edited = copy(LADDER, tmp_path)
    load_approved_scenario(edited)
    (edited / "bundle" / "L0" / "exec_note.md").write_text("Fix exports.\n")
    with pytest.raises(ScenarioNotApproved, match="edited after it was approved"):
        load_approved_scenario(edited)
    with pytest.raises(gate.ApproveError, match="validate again"):
        gate.approve(edited)


class _LeaksFirst(MockLLM):
    """A degrader whose first ``leaky`` replies state a goal-implied fact outright."""

    def __init__(self, statement: str, leaky: int) -> None:
        super().__init__()
        self.statement = statement
        self.leaky = leaky
        self.degrader_calls = 0

    def complete(self, **kwargs):
        if not kwargs["model"].startswith("degrade:"):
            return super().complete(**kwargs)
        self.requests.append(kwargs)
        self.degrader_calls += 1
        reply = json.loads(degrade_mock.respond(str(WRONG), "", [], None).text)
        if self.degrader_calls <= self.leaky:
            reply["bundles"]["L2"]["interview_notes.md"] += f"- {self.statement}\n"
        return make_response("", json.dumps(reply), [], "end_turn")


def test_failures_are_fed_back_to_the_degrader(toy, library, tmp_path):
    implied = next(f for f in toy.facts if f.goal_implied)
    llm = _LeaksFirst(implied.statement, leaky=1)
    result = degrade(toy, library, tmp_path, llm)
    assert result.attempts == 2 and result.report.ok
    retry = [r for r in llm.requests if r["model"].startswith("degrade:")][1]["messages"]
    assert [m["role"] for m in retry] == ["user", "assistant", "user"]
    assert "did not pass these checks" in retry[2]["content"]
    assert "must be left for the reader" in retry[2]["content"]
    assert implied.id not in retry[2]["content"]


def test_the_rerun_loop_is_bounded_and_a_failed_scenario_cannot_be_approved(toy, library, tmp_path):
    implied = next(f for f in toy.facts if f.goal_implied)
    llm = _LeaksFirst(implied.statement, leaky=99)
    result = degrade(toy, library, tmp_path, llm, max_reruns=1)
    assert result.attempts == llm.degrader_calls == 2
    assert not result.report.ok and not result.report.judged
    installed = install_scenario(result, tmp_path / "scenarios")
    with pytest.raises(gate.ApproveError, match="failed validation"):
        gate.approve(installed)


def test_degrader_stops_at_the_spend_cap(toy, library, tmp_path):
    llm = MockLLM()
    with pytest.raises(BudgetExceeded):
        degrade(toy, library, tmp_path, llm, usage=Usage(cost_usd=1.0))
    assert llm.requests == []


def test_the_judge_cannot_be_the_degrader_model(toy, library, tmp_path):
    same = ModelRef(provider="anthropic", model="claude-sonnet-5-5")
    with pytest.raises(ValueError, match="different model"):
        run_degrade_stage(
            toy,
            toy_recipe("wrong"),
            library,
            degrader_ref=same,
            judge_ref=same,
            store=Store(tmp_path),
            sandbox_factory=LocalSandbox,
            usage=Usage(),
            max_cost_usd=1.0,
            llm_factory=lambda provider: MockLLM(),
        )


# --- the command ----------------------------------------------------------------


def test_scenario_command_prints_an_estimate_and_stops(tmp_path):
    from hippo.cli import app

    args = ["scenario", f"path:{TOY}", "--recipes-dir", str(RECIPES), "--estimate"]
    args += ["--recipe", str(RECIPES / "scenario_wrong_directive.yaml")]
    args += ["--judge", "mock:recover:ok", "--store", str(tmp_path)]
    free = CliRunner().invoke(app, [*args, "--degrader", f"mock:degrade:{WRONG}"])
    assert free.exit_code == 0 and "worst case $0.00" in free.output
    paid = CliRunner().invoke(app, [*args, "--degrader", "anthropic:claude-sonnet-5-5"])
    assert paid.exit_code == 0 and "worst case $0." in paid.output
    assert "worst case $0.00" not in paid.output
    assert not any(tmp_path.iterdir())


def test_scenario_command_takes_its_degrader_from_the_experiment_config(tmp_path):
    from hippo.cli import app

    args = ["scenario", f"path:{TOY}", "--recipes-dir", str(RECIPES), "--estimate"]
    args += ["--recipe", str(RECIPES / "scenario_wrong_directive.yaml")]
    args += ["--judge", "mock:recover:ok", "--store", str(tmp_path / "store")]
    none = CliRunner().invoke(app, args)
    assert none.exit_code != 0 and "degrader" in none.output
    config = tmp_path / "exp.yaml"
    experiment = {
        "name": "degrade-unit",
        "tasks": [f"path:{TOY}"],
        "formats": ["raw_facts"],
        "renderer": {"provider": "mock", "model": "mock-echo"},
        "builders": [{"name": "bare", "provider": "mock", "model": "script:x"}],
        "max_cost_usd": 1,
        "degrader": {"provider": "anthropic", "model": "claude-sonnet-5-5"},
    }
    config.write_text(json.dumps(experiment))
    configured = CliRunner().invoke(app, [*args, "-c", str(config)])
    assert configured.exit_code == 0, configured.output
    assert "worst case $0.00" not in configured.output  # the config's paid degrader is priced
    flag = CliRunner().invoke(app, [*args, "-c", str(config), "--degrader", "mock:degrade:x"])
    assert flag.exit_code == 0 and "worst case $0.00" in flag.output  # the flag still wins


def test_scenario_command_refuses_the_local_sandbox_for_repo_sourced_tasks(tmp_path):
    import shutil

    import yaml

    from hippo.cli import app

    root = tmp_path / "task"
    shutil.copytree(TOY, root)
    meta = yaml.safe_load((root / "task.yaml").read_text())
    meta |= {"repo_url": "https://example.invalid/ordex.git", "commit": "a" * 40}
    (root / "task.yaml").write_text(yaml.safe_dump(meta))
    args = ["scenario", f"path:{root}", "--recipes-dir", str(RECIPES), "--store", str(tmp_path)]
    args += ["--recipe", str(RECIPES / "scenario_wrong_directive.yaml"), "--sandbox", "local"]
    args += ["--judge", "mock:recover:ok", "--degrader", f"mock:degrade:{WRONG}"]
    result = CliRunner().invoke(app, args)
    assert result.exit_code != 0
    assert "runs the reference on this machine" in " ".join(result.output.split())
