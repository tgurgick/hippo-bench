"""The ingredient track end to end: tagging, ablation, composed. Mock provider, local sandbox."""

import json
from typing import Any

import pytest
from conftest import REPO, TOY

from hippo.config import ExperimentConfig
from hippo.grade.schema import GradeRow
from hippo.ingredients.ablate import ABLATE_PROMPT
from hippo.ingredients.taxonomy import INGREDIENT_IDS
from hippo.llm.mock import MockLLM
from hippo.pipeline import check_config, estimate, run_experiment, status
from hippo.pipeline.ingredient import composed_formats
from hippo.store import Store
from hippo.verify.judge import JUDGE_PROMPT as GATE_PROMPT
from hippo.write.writer import SYSTEM as WRITER_SYSTEM

JUDGE = "route:fidelity=literal,tagger=absent,specscore=comply_flagged"
IMPLIED = ("standard CSV parser", "already exists at the output path")  # F-012, F-013


def quiet(_: str) -> None:
    return None


def ingredient_config(**over: Any) -> ExperimentConfig:
    data: dict[str, Any] = {
        "name": "ingredient-unit",
        "track": "ingredient",
        "tasks": [f"path:{TOY}"],
        "conditions": ["clean", "hippo"],
        "levels": ["L1"],
        "formats": ["raw_facts", "classic_prd"],
        "ablate_formats": ["classic_prd"],
        "ablate_ingredients": ["success_metric", "priorities", "edge_cases"],
        "renderer": {"provider": "mock", "model": "route:ablate=restate"},
        "judge": {"provider": "mock", "model": JUDGE},
        "writers": [{"provider": "mock", "model": "writer:"}],
        "include_no_spec_baseline": False,
        "builders": [{"name": "bare", "provider": "mock", "model": f"script:{TOY / 'reference'}"}],
        "seeds": 1,
        "budget": {"max_turns": 10},
        "max_cost_usd": 1,
        "snapshot_every_turns": 1,
        "sandbox": "local",
        "formats_dir": str(REPO / "formats"),
    }
    return ExperimentConfig.model_validate(data | over)


@pytest.fixture(scope="module")
def flow(tmp_path_factory):
    store = Store(tmp_path_factory.mktemp("ingredients") / "artifacts")
    cfg = ingredient_config()
    llm = MockLLM()
    rows = run_experiment(cfg, store, llm_factory=lambda _: llm, echo=quiet)
    return cfg, store, llm, rows


def test_every_spec_is_tagged_and_every_row_is_on_the_ingredient_track(flow):
    _, _, _, rows = flow
    # Clean: 2 base formats and 2 ablations (classic_prd has no edge-case section to
    # remove). Hippo L1: 2 scenarios x 2 formats.
    assert len(rows) == 2 + 2 + 2 * 2
    for row in rows:
        GradeRow.model_validate(row)
        assert row["track"] == "ingredient"
        assert set(row["spec"]["ingredients"]) == set(INGREDIENT_IDS)
    by_format = {r["format"]: r for r in rows if r["condition"] == "clean"}
    assert set(by_format) == {
        "raw_facts",
        "classic_prd",
        "classic_prd-no_success_metric",
        "classic_prd-no_priorities",
    }
    parent = by_format["classic_prd"]["spec"]["ingredients"]
    gone = by_format["classic_prd-no_success_metric"]["spec"]
    assert parent["success_metric"] > 0 and gone["ingredients"]["success_metric"] == 0
    assert gone["fidelity_failed"] is False and gone["ingredients"]["goal"] > 0
    # The mock rewriter cannot remove the tier labels, so that variant is kept, flagged.
    assert by_format["classic_prd-no_priorities"]["spec"]["fidelity_failed"] is True
    hippo = [r for r in rows if r["condition"] == "hippo"]
    assert {r["level"] for r in hippo} == {"L1"} and all("hippo" in r for r in hippo)


def test_ablation_goes_through_the_real_gate_and_leaks_no_withheld_fact(flow):
    _, _, llm, _ = flow
    rewrites = [r for r in llm.requests if r["system"] == ABLATE_PROMPT]
    gate = [r for r in llm.requests if r["system"] == GATE_PROMPT]
    writers = [r for r in llm.requests if r["system"] == WRITER_SYSTEM]
    assert rewrites and writers
    # The gate is asked about the withheld facts (its leak check) for the one variant
    # the tagger accepts; no rewriter, writer or builder request ever holds them.
    assert any(IMPLIED[0] in json.dumps(r["messages"]) for r in gate)
    builders = [r for r in llm.requests if r["model"].startswith("script:")]
    for request in rewrites + writers + builders:
        text = json.dumps(request["messages"])
        assert not any(statement in text for statement in IMPLIED)


def test_ingredient_report_renders_and_has_no_composite(flow):
    cfg, store, _, rows = flow
    out = store.root / "reports" / cfg.name / "main"
    report = (out / "report.md").read_text()
    assert "## Ingredient coefficients: Quality (clean)" in report
    assert "## Ingredient coefficients: Quality (hippo_L1)" in report
    assert "## Ablation deltas: Quality (clean)" in report
    assert "classic_prd-no_success_metric" in report
    assert (out / "ablation_deltas.csv").is_file()
    everything = (report + json.dumps(rows)).lower()
    assert "composite" not in everything and "overall score" not in everything


def test_rerun_does_no_new_work(flow):
    cfg, store, _, rows = flow
    llm = MockLLM()
    again = run_experiment(cfg, store, llm_factory=lambda _: llm, echo=quiet)
    assert again == rows and llm.requests == []
    done = status(cfg, store)
    assert (done["planned"], done["built"], done["graded"]) == (2, 2, 2)
    assert done["ingredient"] == {"ablated_formats_at_most": 3, "composed_formats": 0}


def test_composed_design_builds_all_32_configurations(tmp_path):
    cfg = ingredient_config(
        conditions=["clean"],
        formats=["raw_facts"],
        ablate_formats=[],
        writers=[],
        judge=None,
        composed={"design": "fractional_factorial", "resolution": 4},
        concurrency=4,
    )
    rows = run_experiment(cfg, Store(tmp_path / "four"), echo=quiet)
    assert [r["format"] for r in rows] == ["raw_facts", *composed_formats(cfg)]
    assert len(rows) == 33 and estimate(cfg).builds == 33
    presence = [tuple(r["spec"]["ingredients"][i] > 0 for i in INGREDIENT_IDS) for r in rows[1:]]
    assert len(set(presence)) == 32  # every configuration is a different mix
    # With no judge the four ingredients only a judge can find are still tagged by rule
    # here, because the composed sections carry their own headers.
    assert any(all(p) for p in presence) and any(not any(p) for p in presence)


def test_configs_the_ingredient_track_cannot_run_are_refused():
    refused = {
        "needs a 'judge'": {"judge": None, "conditions": ["clean"], "writers": []},
        "'clean' in conditions": {"conditions": ["hippo"]},
        "must also be under 'formats'": {"ablate_formats": ["prfaq"]},
        "verbatim_appendix or omitted": {
            "composed": {"design": "fractional_factorial"},
            "interface_policy": "in_format",
        },
        # The design the config asks for is held against the one make_design builds.
        "resolution: 3} is not supported": {"composed": {"resolution": 3}},
        "design: full_factorial": {"composed": {"design": "full_factorial"}},
    }
    for message, over in refused.items():
        with pytest.raises(ValueError, match=message):
            check_config(ingredient_config(**over))
    check_config(ingredient_config(composed={"design": "fractional_factorial", "resolution": 4}))
    with pytest.raises(ValueError, match="scenarios_dir"):  # scenarios live under each task
        ingredient_config(scenarios_dir="scenarios")
