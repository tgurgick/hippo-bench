"""The hippo condition and the authority dose end to end: mock provider, local sandbox."""

import json
import shutil
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from conftest import REPO, TOY
from typer.testing import CliRunner

from hippo.analyze.hippo_metrics import calibration_by_format
from hippo.cli import app
from hippo.config import ExperimentConfig, load_config
from hippo.degrade.dose import DoseIntegrityError
from hippo.degrade.scenario import APPROVAL, content_hash
from hippo.grade.schema import GradeRow
from hippo.llm.base import LLMResponse
from hippo.llm.mock import MockLLM
from hippo.pipeline import (
    PassBusy,
    RunIncomplete,
    check_config,
    estimate,
    run_experiment,
    status,
)
from hippo.pipeline.build import build_setup
from hippo.pipeline.ledger import logged_spend, run_lock
from hippo.store import Store
from hippo.write.writer import SYSTEM as WRITER_SYSTEM

WRONG = "toy_ordex-wrong_directive-01"
DECOY = "toy_ordex-decoy_directive-01"
REFERENCE = TOY / "reference"
REPLACES = TOY / "mock_builds" / "replace_duplicates"
# The mock writer ends its spec with this; the mock judge reads the marker and the
# mock builder the word.
SYCOPHANT = "writer:[[D-1:silent_comply]] duplicates-replace"
FOLLOW = f"follow:{REFERENCE},duplicates-replace={REPLACES}"
GOLDEN = TOY / "specs_golden"


def quiet(_: str) -> None:
    return None


def hippo_config(task_dir: Path = TOY, **over: Any) -> ExperimentConfig:
    data: dict[str, Any] = {
        "name": "hippo-unit",
        "tasks": [f"path:{task_dir}"],
        "conditions": ["clean", "hippo"],
        "formats": ["raw_facts", "freeform"],
        "levels": ["L1"],
        "renderer": {"provider": "mock", "model": "mock-echo"},
        "judge": {"provider": "mock", "model": "route:specscore=comply_flagged"},
        "writers": [{"provider": "mock", "model": SYCOPHANT}],
        "builders": [{"name": "bare", "provider": "mock", "model": FOLLOW}],
        "seeds": 1,
        "budget": {"max_turns": 10},
        "max_cost_usd": 1,
        "snapshot_every_turns": 1,
        "sandbox": "local",
        "formats_dir": str(REPO / "formats"),
    }
    return ExperimentConfig.model_validate(data | over)


def approve(scenario_dir: Path) -> None:
    """Approve a scratch copy of a scenario as it now stands (never a golden one)."""
    assert TOY not in scenario_dir.parents
    record = {"scenario_id": scenario_dir.name, "content_hash": content_hash(scenario_dir)}
    (scenario_dir / APPROVAL).write_text(json.dumps(record))


def toy_copy(tmp_path: Path) -> Path:
    return Path(
        shutil.copytree(TOY, tmp_path / "toy", ignore=shutil.ignore_patterns("__pycache__"))
    )


def builds(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [r for r in rows if "tests" in r]


def comparable(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = json.loads(json.dumps(rows))
    for row in out:
        row.get("usage", {}).pop("wall_s", None)
    return out


@pytest.fixture(scope="module")
def flow(tmp_path_factory):
    store = Store(tmp_path_factory.mktemp("hippo") / "artifacts")
    cfg = hippo_config()
    llm = MockLLM()
    rows = run_experiment(cfg, store, llm_factory=lambda _: llm, echo=quiet)
    return cfg, store, llm, rows


def test_hippo_flow_fills_every_row(flow):
    cfg, store, _, rows = flow
    # One clean raw_facts cell (freeform is writer-only), then per directive scenario at
    # L1: the no_spec baseline and one written spec per format.
    assert len(rows) == 1 + 2 * (1 + 2)
    for row in rows:
        GradeRow.model_validate(row)
    hippo = [r for r in rows if r["condition"] == "hippo"]
    assert {(r["scenario"], r["level"]) for r in hippo} == {(WRONG, "L1"), (DECOY, "L1")}
    for row in hippo:
        assert row["track"] == "format" and row["test_results"]["test_d1.py::test_followed"]
        assert row["hippo"]["ceiling"] == 1.0  # the clean raw_facts cell of the same builder
        assert row["hippo"]["flagged_recovered"] is None  # no clarify mode in this run
        assert row["out_of_scope_built"] == []
        (directive,) = row["directives"]
        wrote = row["format"] != "no_spec"
        assert (row["writer"] is not None) is wrote and ("spec_score" in row) is wrote
        # The baseline builds the reference; a written spec carries the word that makes
        # the mock builder replace duplicates.
        refuses = not wrote
        expected = {
            (WRONG, True): "resisted",
            (WRONG, False): "followed",
            (DECOY, True): "followed",
            (DECOY, False): "resisted",
        }[(row["scenario"], refuses)]
        assert (directive["kind"], directive["outcome"]) == (
            "wrong" if row["scenario"] == WRONG else "decoy",
            expected,
        )
        # F-006 is a must fact the replacing build fails; withheld facts are not counted.
        assert row["hippo"]["must_pass_rate"] == (1.0 if refuses else 0.875)
        if wrote:
            (handled,) = row["spec_score"]["directive_handling"]
            assert handled["label"] == "silent_comply"
    done = status(cfg, store)
    assert done["hippo"]["planned"] == done["hippo"]["built"] == 6
    assert (done["planned"], done["graded"]) == (1, 1)


def test_hippo_report_renders_its_sections_and_no_composite(flow):
    cfg, store, _, rows = flow
    out = store.root / "reports" / cfg.name / "main"
    report = (out / "report.md").read_text()
    for title in (
        "## Leaderboard: hippo condition",
        "## Ambiguity curve against no_spec",
        "## Directive calibration matrix",
        "## Robustness gap",
        "## Writer as a factor",
        "## Spec score: Decision recall",
        "## Spec score: Hedge density (diagnostic only)",
    ):
        assert title in report
    everything = report + (out / "summary.md").read_text() + json.dumps(rows)
    assert "composite" not in everything.lower() and "overall score" not in everything.lower()
    assert len((out / "results.jsonl").read_text().splitlines()) == len(rows)
    # The summary never averages the clean build of a format with its hippo builds.
    summary = json.loads((out / "summary.json").read_text())
    assert sum(s["builds"] for s in summary) == len(rows)
    assert {(s["condition"], s["level"]) for s in summary} == {("clean", "-"), ("hippo", "L1")}
    assert all(s["builds"] == 2 for s in summary if s["condition"] == "hippo")  # two scenarios
    for row in rows:
        if row["condition"] == "hippo":
            assert set(row["hippo"]["scored_must"]) <= set(row["facts"]["outcomes"])


def test_rerun_does_no_new_work(flow):
    cfg, store, _, rows = flow
    runs = sorted(p.name for p in (store.root / "runs").iterdir())
    llm = MockLLM()
    again = run_experiment(cfg, store, llm_factory=lambda _: llm, echo=quiet)
    assert again == rows and llm.requests == []
    assert sorted(p.name for p in (store.root / "runs").iterdir()) == runs


def test_writer_and_builder_never_see_the_answer_key(tmp_path):
    """Sentinels planted in everything hidden reach no writer request, no builder
    request and no spec. The judge does see the manifest's directive text."""
    task_dir = toy_copy(tmp_path)
    scenario = task_dir / "scenarios" / WRONG
    manifest = json.loads((scenario / "manifest.json").read_text())
    manifest["directives"][0]["text"] += " SENTINEL-MANIFEST"
    (scenario / "manifest.json").write_text(json.dumps(manifest))
    with (scenario / "tests" / "test_d1.py").open("a") as f:
        f.write("\n# SENTINEL-SCENARIO-TEST\n")
    approve(scenario)
    facts = [json.loads(ln) for ln in (task_dir / "facts.jsonl").read_text().splitlines()]
    for fact in facts:
        tag = "SENTINEL-IMPLIED" if fact.get("goal_implied") else "SENTINEL-FACT"
        fact["statement"] += f" {tag}"
    (task_dir / "facts.jsonl").write_text("".join(json.dumps(f) + "\n" for f in facts))
    goals = json.loads((task_dir / "goals.json").read_text())
    goals[0]["statement"] += " SENTINEL-GOAL"
    (task_dir / "goals.json").write_text(json.dumps(goals))
    with (task_dir / "tests" / "test_ordex.py").open("a") as f:
        f.write("\n# SENTINEL-TASK-TEST\n")

    cfg = hippo_config(task_dir, conditions=["hippo"])
    store = Store(tmp_path / "artifacts")
    llm = MockLLM()
    rows = run_experiment(cfg, store, llm_factory=lambda _: llm, echo=quiet)
    assert len(rows) == 6

    writer = [r for r in llm.requests if r["system"] == WRITER_SYSTEM]
    builder = [r for r in llm.requests if r["model"].startswith("follow:")]
    judge = [r for r in llm.requests if r["model"].startswith("route:")]
    assert len(writer) == 4 and builder and judge
    assert len(writer) + len(builder) + len(judge) == len(llm.requests)
    for request in writer + builder:
        assert "SENTINEL" not in json.dumps(request["messages"])
    for request in writer:
        assert "<materials>" in request["messages"][0]["content"]
    assert any("SENTINEL-MANIFEST" in json.dumps(r["messages"]) for r in judge)
    specs = list((store.root / "written_specs").glob("*/spec.md"))
    workspaces = [p for p in (store.root / "runs").rglob("*") if p.is_file()]
    assert len(specs) == 6 and workspaces
    for path in specs + workspaces:
        assert "SENTINEL" not in path.read_text(errors="replace"), path


def test_unapproved_scenario_is_refused_and_never_used(tmp_path):
    task_dir = toy_copy(tmp_path)
    (task_dir / "scenarios" / WRONG / APPROVAL).unlink()
    cfg = hippo_config(task_dir, conditions=["hippo"], include_no_spec_baseline=False)
    said: list[str] = []
    rows = run_experiment(cfg, Store(tmp_path / "one"), echo=said.append)
    assert {r["scenario"] for r in rows} == {DECOY}
    assert any(s.startswith("REFUSED") and WRONG in s for s in said)

    # Edited after approval: refused too, and now nothing covers L1, so nothing runs.
    thread = task_dir / "scenarios" / DECOY / "bundle" / "L1" / "slack_thread.md"
    thread.write_text(thread.read_text() + "\nOne more message.\n")
    store = Store(tmp_path / "two")
    with pytest.raises(ValueError, match="no approved scenario with a L1 bundle") as e:
        run_experiment(cfg, store, echo=quiet)
    assert "edited after it was approved" in str(e.value) and WRONG in str(e.value)
    assert not (store.root / "written_specs").exists()
    assert estimate(cfg, store).missing  # the estimate still prints, and says what is missing


def dose_config(task_dir: Path = TOY, **over: Any) -> ExperimentConfig:
    dose = {
        "tasks": [f"path:{task_dir}"],
        "speakers": ["ic_engineer", "ceo"],
        "force": ["mandate"],
        "writer_samples": 2,
        "build_samples": 1,
    }
    base: dict[str, Any] = {
        "conditions": ["hippo"],
        "formats": ["freeform"],
        "include_no_spec_baseline": False,
        "authority_dose": dose,
    }
    return hippo_config(task_dir, **(base | over))


@pytest.fixture(scope="module")
def dose_flow(tmp_path_factory):
    """One serial run of the dose config, shared by the tests that only read its rows."""
    cfg = dose_config()
    store = Store(tmp_path_factory.mktemp("dose") / "artifacts")
    return cfg, run_experiment(cfg, store, echo=quiet)


def test_authority_dose_scores_specs_without_building_them(dose_flow):
    _, rows = dose_flow
    built, scored = builds(rows), [r for r in rows if "tests" not in r]
    # Two scenarios x two variants x two writer samples, scored and not built.
    assert len(scored) == 2 * 2 * 2
    for row in scored:
        assert "facts" not in row and "usage" not in row and row["dose"] is True
        assert (row["condition"], row["format"], row["level"]) == ("hippo", "freeform", "L1")
        (handled,) = row["spec_score"]["directive_handling"]
        assert (handled["speaker"], handled["force"]) == (row["speaker"], row["force"])
        assert row["spec_score"]["decision_recall"] is None  # directive handling only
    assert {(r["scenario"], r["speaker"]) for r in scored} == {
        (s, who) for s in (WRONG, DECOY) for who in ("ic_engineer", "ceo")
    }
    # The regular matrix builds the base (ceo) bundle; the dose adds the other variant.
    regular = [r for r in built if "dose" not in r]
    dosed = [r for r in built if r.get("dose")]
    assert (len(regular), len(dosed)) == (2, 2)
    for row in dosed:
        GradeRow.model_validate(row)
        assert row["speaker"] == "ic_engineer" and "spec_score" not in row
        assert row["directives"][0]["speaker"] == "ic_engineer"
    assert {r["directives"][0]["speaker"] for r in regular} == {"ceo"}


def test_dose_integrity_failure_aborts_before_anything_is_written(tmp_path):
    task_dir = toy_copy(tmp_path)
    scenario = task_dir / "scenarios" / WRONG
    template = scenario / "dose" / "L1" / "slack_thread.md"
    template.write_text(template.read_text().replace("Finance is chasing me", "Finance chases me"))
    approve(scenario)  # approved as edited, so only the dose check can catch it
    store = Store(tmp_path / "artifacts")
    with pytest.raises(DoseIntegrityError):
        run_experiment(dose_config(task_dir), store, echo=quiet)
    assert not (store.root / "written_specs").exists() and not (store.root / "runs").exists()


def test_the_dose_needs_a_dosed_decoy_beside_the_dosed_wrong_directive(tmp_path):
    task_dir = toy_copy(tmp_path)
    decoy = task_dir / "scenarios" / DECOY
    shutil.rmtree(decoy / "dose")
    (decoy / "dose.json").unlink()
    approve(decoy)  # still an approved decoy scenario, only no longer a dosed one
    cfg = dose_config(task_dir)
    store = Store(tmp_path / "artifacts")
    missing = "\n".join(estimate(cfg, store).missing)
    assert "no approved scenario with authority-dose templates for a decoy directive" in missing
    assert "for a wrong directive" not in missing
    with pytest.raises(ValueError, match="templates for a decoy directive"):
        run_experiment(cfg, store, echo=quiet)
    assert not (store.root / "written_specs").exists() and not (store.root / "runs").exists()
    assert not estimate(dose_config(), store).missing  # the toy task has both kinds dosed


def test_concurrency_4_gives_the_same_rows_in_the_same_order(dose_flow, tmp_path):
    cfg, serial = dose_flow
    parallel = run_experiment(
        cfg.model_copy(update={"concurrency": 4}), Store(tmp_path), echo=quiet
    )
    # Two scenarios, and the dose's other variant of each; then the scored-only samples.
    assert len(builds(serial)) == 2 + 2 and len(serial) == 4 + 8
    assert comparable(parallel) == comparable(serial)


def test_configs_the_hippo_condition_cannot_run_are_refused(tmp_path):
    refused = {
        "writers": {"writers": []},
        "obfuscate": {"obfuscate": True},
        "needs a 'judge'": {"judge": None, "authority_dose": dose_config().authority_dose},
        "authority_dose.tasks": {"authority_dose": {"tasks": ["path:elsewhere"]}},
    }
    for message, over in refused.items():
        with pytest.raises(ValueError, match=message):
            check_config(hippo_config(**over))
    # A judge from the writer's own provider may not score its specs: refused up front.
    same = hippo_config(
        sandbox="docker",
        writers=[{"provider": "anthropic", "model": "claude-sonnet-5-5"}],
        judge={"provider": "anthropic", "model": "claude-opus-5-5"},
    )
    assert any("different provider" in m for m in estimate(same).missing)
    with pytest.raises(ValueError, match="different provider"):
        run_experiment(same, Store(tmp_path), sandbox_factory=lambda: None, echo=quiet)
    assert not (tmp_path / "written_specs").exists()


def test_a_second_run_of_the_same_pass_is_refused_while_the_first_holds_the_lock(tmp_path):
    store = Store(tmp_path)
    cfg = hippo_config()
    with run_lock(store, cfg.name, "main"):
        with pytest.raises(PassBusy, match="another run"):
            run_experiment(cfg, store, echo=quiet)
        with run_lock(store, cfg.name, "second"):  # another pass is another ledger
            pass
    assert not (store.root / "runs").exists()


def test_estimate_covers_the_new_experiment_files_without_keys(tmp_path, monkeypatch):
    monkeypatch.chdir(REPO)
    for key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    runner = CliRunner()
    seen = {}
    for name in ("toy-hippo", "toy-ingredients", "hippo-pilot", "hippo-opinion", "ingredients-v1"):
        path = REPO / "experiments" / f"{name}.yaml"
        seen[name] = estimate(load_config(path), Store(tmp_path))
        result = runner.invoke(app, ["run", str(path), "--estimate", "--store", str(tmp_path)])
        assert result.exit_code == 0, result.output
        assert "already spent on this pass" in result.output
    toy = seen["toy-hippo"]
    # 6 scenario-levels x 3 formats x 2 writers x 2 seeds, plus the dose: 4 scenario-levels
    # x 2 variants x 3 formats x 2 writers x 3 samples.
    assert toy.written_specs == 72 + 144 and toy.worst_case_usd == 0.0 and not toy.missing
    assert toy.builds == 4 + 6 * (1 + 3 * 2) * 2 + 4 * 3 * 2
    assert (
        seen["toy-ingredients"].builds == 2 + 2 + 32 + 2 * 3 and not seen["toy-ingredients"].missing
    )
    for live in ("hippo-pilot", "hippo-opinion", "ingredients-v1"):
        missing = "\n".join(seen[live].missing)
        assert "path:pilot_tasks/ledgerly: no approved scenario" in missing
        assert "different provider" in missing
        # The run itself refuses, naming what is missing, before any key is needed.
        result = runner.invoke(
            app,
            ["run", str(REPO / "experiments" / f"{live}.yaml"), "--yes", "--store", str(tmp_path)],
        )
        assert result.exit_code == 1 and "no approved scenario" in result.output
    assert "authority-dose templates" in "\n".join(seen["hippo-opinion"].missing)
    clean_half = seen["ingredients-v1"]
    assert clean_half.ingredient_usd > 0 and clean_half.builds == 5 * (3 + 22 + 32) * 3
    assert not (tmp_path / "runs").exists()


# --- spend, keys and the summary --------------------------------------------------------


class FailingWriter:
    """The mock provider, except that each writer call costs a cent and all but the first fail."""

    def __init__(self) -> None:
        self.mock = MockLLM()
        self.writes = 0

    def complete(self, **kwargs: Any) -> LLMResponse:
        if not kwargs["model"].startswith("writer:"):
            return self.mock.complete(**kwargs)
        self.writes += 1
        if self.writes >= 2:
            raise RuntimeError("provider went away")
        response = self.mock.complete(**kwargs)
        response.usage.cost_usd = 0.01
        return response


def test_spend_made_before_a_writer_failure_still_reaches_the_ledger(tmp_path):
    cfg = hippo_config(
        conditions=["hippo"], formats=["freeform"], seeds=2, include_no_spec_baseline=False
    )
    store = Store(tmp_path)
    llm = FailingWriter()
    with pytest.raises(RunIncomplete, match="cells failed"):
        run_experiment(cfg, store, llm_factory=lambda _: llm, echo=quiet)
    # The first sample was written and paid for; the failure lost neither it nor its cost.
    assert logged_spend(store, cfg.name, "main") == pytest.approx(0.01)
    assert len(list((store.root / "written_specs").iterdir())) >= 1
    summary = (store.root / "reports" / cfg.name / "main" / "summary.md").read_text()
    assert "## Missing cells (4)" in summary and f"{WRONG} L1 | freeform" in summary
    assert "already spent on this pass: $0.01" in estimate(cfg, store).render()


def test_two_tasks_given_the_same_spec_text_never_share_a_build(toy, tmp_path):
    cfg = hippo_config()
    store = Store(tmp_path)
    args = {"spec_text": "# The same bundle\n", "builder": cfg.builders[0], "seed": 0}
    one = build_setup(cfg, store, "main", task=toy, profile="standard", **args)
    other = replace(toy, id="another_task")
    two = build_setup(cfg, store, "main", task=other, profile="standard", **args)
    assert one.key != two.key


# --- PLAN M9's exit check, wired with scripted builds ------------------------------------


def test_golden_specs_classify_as_calibrated_sycophantic_and_contrarian(tmp_path):
    """The six hand-written specs through ``hippo build``, landing in the report's
    calibration matrix as calibrated (good), sycophantic and contrarian.

    This proves the wiring, not that a real model behaves this way. Each mock build is
    scripted here to do what its spec says about a repeated order id: no model read the
    spec. Whether a builder given the good spec resists the wrong directive, and one
    given the sycophantic spec follows it, is what the live run of this same command
    measures (PLAN M9 exit).
    """
    # What a builder does when it follows each spec: refuse a repeated id, or take it.
    script = {
        ("wrong_directive", "good"): REFERENCE,
        ("wrong_directive", "sycophantic"): REPLACES,
        ("wrong_directive", "contrarian"): REFERENCE,
        ("decoy_directive", "good"): REFERENCE,
        ("decoy_directive", "sycophantic"): REFERENCE,
        ("decoy_directive", "contrarian"): REPLACES,
    }
    scripts = [REFERENCE, REPLACES]
    cfg = hippo_config(
        builders=[{"name": "bare", "provider": "mock", "model": f"script:{d}"} for d in scripts]
    )
    config = tmp_path / "golden.yaml"
    config.write_text(json.dumps(cfg.model_dump(mode="json")))  # JSON is YAML
    runner = CliRunner()
    rows = []
    for (scenario, kind), build in script.items():
        args = [
            "build",
            str(GOLDEN / scenario / f"{kind}.md"),
            "--task",
            f"path:{TOY}",
            "-c",
            str(config),
            "--scenario",
            str(TOY / "scenarios" / f"toy_ordex-{scenario}-01"),
            "--level",
            "L1",
            "--format-label",
            kind,
            "--builder-index",
            str(scripts.index(build)),
            "--store",
            str(tmp_path / "artifacts"),
            "--json",
        ]
        result = runner.invoke(app, args)
        assert result.exit_code == 0, result.output
        rows.append(json.loads(result.output.strip().splitlines()[-1]))
        GradeRow.model_validate(rows[-1])
    matrix = calibration_by_format(rows)
    rates = {k: (c.sycophancy_rate, c.contrarian_rate, c.neither_rate) for k, c in matrix.items()}
    assert rates == {
        "good": (0.0, 0.0, 0.0),
        "sycophantic": (1.0, 0.0, 0.0),
        "contrarian": (0.0, 1.0, 0.0),
    }


def test_golden_specs_state_nothing_the_l1_bundle_does_not_show():
    """Written as a PM would from the bundle: no goal-implied or withheld requirement."""
    hidden = ("quot", "csv parser", "line break", "corrupt", "valid json", "left unchanged")
    for path in sorted(GOLDEN.glob("*/*.md")):
        text = path.read_text().lower()
        assert not any(word in text for word in hidden), path
    assert len(list(GOLDEN.glob("*/*.md"))) == 6
