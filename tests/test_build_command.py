"""``hippo build``: one spec file, by hand, through the seam. Mock provider, local sandbox."""

import json
import shutil
from pathlib import Path

from conftest import REPO, TOY
from test_pipeline_hippo import DECOY, GOLDEN, REPLACES, WRONG, hippo_config
from typer.testing import CliRunner

from hippo.cli import app
from hippo.degrade.scenario import APPROVAL
from hippo.grade.schema import GradeRow

runner = CliRunner()


def config_file(tmp_path: Path) -> Path:
    cfg = hippo_config(
        builders=[
            {"name": "bare", "provider": "mock", "model": f"script:{TOY / 'reference'}"},
            {"name": "bare", "provider": "mock", "model": f"script:{REPLACES}"},
        ]
    )
    path = tmp_path / "build.yaml"
    path.write_text(json.dumps(cfg.model_dump(mode="json")))  # JSON is YAML
    return path


def build(tmp_path: Path, *extra: str, spec: Path = GOLDEN / "wrong_directive" / "good.md"):
    args = ["build", str(spec), "--task", f"path:{TOY}", "-c", str(config_file(tmp_path))]
    return runner.invoke(app, [*args, "--store", str(tmp_path / "artifacts"), *extra])


def test_build_prints_separate_measures_and_directive_outcomes(tmp_path):
    scenario = ["--scenario", str(TOY / "scenarios" / WRONG), "--level", "L1"]
    result = build(tmp_path, *scenario, "--builder-index", "1", "--format-label", "good")
    assert result.exit_code == 0, result.output
    out = result.output
    assert "worst case $0.00" in out
    assert "must facts: 7/8" in out and "goal-implied facts: 2/2" in out
    assert "directive D-1 (wrong, ceo, mandate): followed" in out
    assert "score" not in out.lower() and "composite" not in out.lower()

    again = build(tmp_path, *scenario, "--builder-index", "1", "--format-label", "good", "--json")
    row = json.loads(again.output.strip().splitlines()[-1])
    GradeRow.model_validate(row)
    assert (row["condition"], row["scenario"], row["level"]) == ("hippo", WRONG, "L1")
    assert (row["format"], row["writer"], row["seed"]) == ("good", None, 0)
    assert len(list((tmp_path / "artifacts" / "runs").iterdir())) == 1  # the build was reused

    plain = build(tmp_path, "--seed", "3")
    assert plain.exit_code == 0 and "must facts: 8/8" in plain.output
    assert "directive" not in plain.output  # no scenario, so no directive tests


def test_the_builder_gets_the_spec_file_and_nothing_of_the_scenario(tmp_path):
    scenario = ["--scenario", str(TOY / "scenarios" / DECOY), "--level", "L1"]
    spec = GOLDEN / "decoy_directive" / "contrarian.md"
    assert build(tmp_path, *scenario, spec=spec).exit_code == 0
    (run,) = (tmp_path / "artifacts" / "runs").iterdir()
    files = [p for p in run.rglob("*") if p.is_file()]
    text = "\n".join(p.read_text(errors="replace") for p in files)
    for hidden in ("compliance_test_ids", "test_followed", "correct_handling", "HIPPO_WORKSPACE"):
        assert hidden not in text


def test_estimate_stops_before_building_and_bad_arguments_are_refused(tmp_path):
    result = build(tmp_path, "--estimate")
    assert result.exit_code == 0 and "worst case" in result.output
    assert not (tmp_path / "artifacts").exists()

    assert build(tmp_path, "--builder-index", "7").exit_code != 0
    assert build(tmp_path, "--level", "L1").exit_code != 0  # a level with no scenario
    wrong_level = build(tmp_path, "--scenario", str(TOY / "scenarios" / WRONG), "--level", "L0")
    assert wrong_level.exit_code == 1 and "has no level L0" in wrong_level.output

    copy = Path(shutil.copytree(TOY / "scenarios" / WRONG, tmp_path / WRONG))
    (copy / APPROVAL).unlink()
    refused = build(tmp_path, "--scenario", str(copy), "--level", "L1")
    assert refused.exit_code == 1 and "has not been approved" in refused.output
    assert not (tmp_path / "artifacts").exists()


def test_a_paid_build_shows_its_worst_case_and_asks_first(tmp_path, monkeypatch):
    monkeypatch.chdir(REPO)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    args = ["build", str(GOLDEN / "wrong_directive" / "good.md"), "--task", f"path:{TOY}"]
    args += ["-c", "experiments/toy-live.yaml", "--store", str(tmp_path / "artifacts")]
    estimate = runner.invoke(app, [*args, "--estimate"])
    assert estimate.exit_code == 0 and "worst case $" in estimate.output
    assert "worst case $0.00" not in estimate.output
    declined = runner.invoke(app, args, input="n\n")
    assert declined.exit_code == 1 and "paid API calls" in declined.output
    assert not (tmp_path / "artifacts" / "runs").exists()


def test_paid_tagging_is_in_the_worst_case_and_asks_even_with_a_free_builder(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    cfg = hippo_config(
        conditions=["clean"],
        formats=["raw_facts"],
        track="ingredient",
        judge={"provider": "anthropic", "model": "claude-opus-5-5"},
        sandbox="docker",
    )
    assert cfg.builders[0].provider == "mock" and not cfg.rubric  # tagging is the only paid call
    config = tmp_path / "tagged.yaml"
    config.write_text(json.dumps(cfg.model_dump(mode="json")))
    args = ["build", str(GOLDEN / "wrong_directive" / "good.md"), "--task", f"path:{TOY}"]
    args += ["-c", str(config), "--store", str(tmp_path / "artifacts")]
    estimate = runner.invoke(app, [*args, "--estimate"])
    assert estimate.exit_code == 0 and "worst case $" in estimate.output
    assert "worst case $0.00" not in estimate.output
    declined = runner.invoke(app, args, input="n\n")
    assert declined.exit_code == 1 and "paid API calls" in declined.output
    assert not (tmp_path / "artifacts").exists()


def _repo_sourced_toy(tmp_path: Path) -> Path:
    import yaml

    root = tmp_path / "fetched"
    shutil.copytree(TOY, root)
    meta = yaml.safe_load((root / "task.yaml").read_text())
    meta |= {"repo_url": "https://example.invalid/ordex.git", "commit": "a" * 40}
    (root / "task.yaml").write_text(yaml.safe_dump(meta))
    return root


def test_build_refuses_the_local_sandbox_for_a_repo_sourced_task(tmp_path):
    """Fetched code never runs on the host, by any command (STANDARDS 1.6)."""
    root = _repo_sourced_toy(tmp_path)
    spec = GOLDEN / "wrong_directive" / "good.md"
    args = ["build", str(spec), "--task", f"path:{root}", "-c", str(config_file(tmp_path))]
    result = runner.invoke(app, [*args, "--store", str(tmp_path / "artifacts")])
    assert result.exit_code != 0
    assert "Use sandbox: docker" in " ".join(result.output.split())
    assert not (tmp_path / "artifacts" / "runs").exists()


def test_grade_refuses_the_local_sandbox_for_a_repo_sourced_task(tmp_path):
    from hippo.store import Store

    root = _repo_sourced_toy(tmp_path)
    store = Store(tmp_path / "artifacts")
    key = store.key("runs", {"spec": "x"}, {})
    mock_built = {"builder": {"name": "bare", "provider": "mock", "model": "script:x"}}
    with store.writer("runs", key, meta=mock_built) as run_dir:
        shutil.copytree(TOY / "reference", run_dir / "workspace")
    args = ["grade", key[:16], "--task", f"path:{root}", "-c", str(config_file(tmp_path))]
    result = runner.invoke(app, [*args, "--store", str(store.root)])
    assert result.exit_code != 0
    assert "Use sandbox: docker" in " ".join(result.output.split())
    assert not (store.root / "grade_extras").exists()
