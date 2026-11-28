"""M4: the rename map, the task transformation and its validation (SPEC §3.3)."""

import json
import shutil
from pathlib import Path

import pytest
import yaml
from conftest import TOY
from typer.testing import CliRunner

from hippo.changes.model import list_change_requests
from hippo.cli import app
from hippo.config import ModelRef
from hippo.extract.judge import BudgetExceeded
from hippo.llm.mock import MockLLM
from hippo.obfuscate.mapping import (
    MAP_JSON,
    MAP_YAML,
    MapError,
    ObfuscationMap,
    load_map,
    parse_map,
    rename,
    validate_map,
)
from hippo.obfuscate.propose import propose_map, write_map_yaml
from hippo.obfuscate.stage import (
    STAGE,
    ObfuscationError,
    obfuscate_task,
    obfuscated_task_dir,
)
from hippo.obfuscate.transform import leftovers, transform_task
from hippo.sandbox.local import LocalSandbox
from hippo.sources.testscan import collect_tests
from hippo.store import Store
from hippo.tasks import load_task

ORIGINAL_NAMES = ("ordex", "customer", "export")


def no_sandbox() -> LocalSandbox:
    raise AssertionError("a stored result must be reused without a sandbox")


@pytest.fixture
def store(tmp_path) -> Store:
    return Store(tmp_path / "artifacts")


@pytest.fixture(scope="module")
def obfuscated(tmp_path_factory) -> tuple[Store, Path]:
    store = Store(tmp_path_factory.mktemp("obf") / "artifacts")
    out = obfuscate_task(TOY, load_map(TOY), store, LocalSandbox, echo=lambda _: None)
    return store, out


def toy_copy(tmp_path: Path, *, with_map: bool = True) -> Path:
    root = tmp_path / "toy"
    shutil.copytree(TOY, root)
    if not with_map:
        (root / MAP_YAML).unlink()
    return root


# --- the replacement rule ----------------------------------------------------------


def test_rename_is_word_bounded_and_keeps_case():
    r = {"order": "parcel", "ordex": "tallix"}
    assert rename("order Order ORDER", r) == "parcel Parcel PARCEL"
    # Identifier parts count as words: snake_case, camelCase and constants.
    assert rename("order_store OrderStore ORDER_LIMIT getOrder", r) == (
        "parcel_store ParcelStore PARCEL_LIMIT getParcel"
    )
    # A longer word that merely contains the name is a different word.
    assert rename("orders border reorder", r) == "orders border reorder"
    assert rename("python -m ordex; test_ordex.py::test_x", r) == (
        "python -m tallix; test_tallix.py::test_x"
    )


def test_rename_does_not_swallow_string_escapes():
    # In source text "\torder" is a tab escape followed by the word, not the word "torder".
    assert rename(r'"\torder\norder"', {"order": "parcel"}) == r'"\tparcel\nparcel"'


@pytest.mark.parametrize(
    ("data", "complaint"),
    [
        ({"project": {"ordex": "tallix"}, "domain_nouns": {"customer": "tallix"}}, "collide"),
        ({"domain_nouns": {"list": "roster"}}, "keyword, builtin or stdlib"),
        ({"domain_nouns": {"match": "pairing"}}, "keyword, builtin or stdlib"),
        ({"domain_nouns": {"customer": "json"}}, "keyword, builtin or stdlib"),
        ({"domain_nouns": {"order": "reorder"}}, "contains the original"),
        ({"domain_nouns": {"order": "parcel", "parcel": "crate"}}, "contains the original"),
        ({"project": {"ordex": "tallix"}, "packages": {"ordex": "other"}}, "two targets"),
        ({"project": {"flask-login": "tallix"}}, "one lowercase word"),
        ({"project": {"ordex": "ordex"}}, "renamed to itself"),
        ({}, "renames nothing"),
    ],
)
def test_unsafe_maps_are_rejected(data, complaint):
    problems = validate_map(ObfuscationMap.model_validate(data))
    assert any(complaint in p for p in problems), problems
    with pytest.raises(MapError):
        parse_map(data)


def test_same_entry_in_two_groups_is_fine():
    data = {"project": {"ordex": "tallix"}, "packages": {"ordex": "tallix"}}
    assert parse_map(data).renames() == {"ordex": "tallix"}


# --- the toy task ------------------------------------------------------------------


def test_obfuscated_toy_loads_and_passes_its_own_tests(obfuscated):
    store, out = obfuscated
    task = load_task(out)
    assert task.meta.reference_passes is True
    check = json.loads((out / "reference_check.json").read_text())
    assert check["ok"] and check["passed"] == check["tests"] == 21
    assert json.loads((out / MAP_JSON).read_text()) == load_map(TOY).model_dump()
    assert (out / "reference" / "tallix" / "__main__.py").exists()
    assert (out / "tests" / "test_tallix.py").exists()
    # The pipeline's lookup finds it, and a second run reuses it without a sandbox.
    assert obfuscated_task_dir(TOY, store) == out
    assert obfuscate_task(TOY, load_map(TOY), store, no_sandbox, echo=lambda _: None) == out


def test_no_original_name_survives(obfuscated):
    _, out = obfuscated
    assert leftovers(out, load_map(TOY)) == []
    # An independent check that does not share the transformer's word-cutting.
    harness_records = {"task.yaml", MAP_JSON, "_meta.json"}
    for path in out.rglob("*"):
        rel = str(path.relative_to(out)).lower()
        text = path.read_text().lower() if path.is_file() and rel not in harness_records else ""
        for name in ORIGINAL_NAMES:
            assert name not in rel, f"{name} in path {rel}"
            assert name not in text, f"{name} in {rel}"
    meta = yaml.safe_load((out / "task.yaml").read_text())
    assert meta["id"] == "toy_ordex"  # provenance stays; nothing else in task.yaml may leak
    assert meta["entrypoints"] == ["python -m tallix"]
    assert "{tests_dir}" in meta["test_cmd"] and "{junit}" in meta["test_cmd"]


def test_flags_ids_and_test_mapping_survive(obfuscated):
    _, out = obfuscated
    before, after = load_task(TOY), load_task(out)
    assert [g.id for g in after.goals] == [g.id for g in before.goals]
    keep = ("id", "category", "priority", "testable", "goal_ids", "goal_implied")
    assert [f.model_dump(include=set(keep)) for f in after.facts] == [
        f.model_dump(include=set(keep)) for f in before.facts
    ]
    assert {f.id for f in after.facts if f.goal_implied} == {"F-012", "F-013"}
    renames = load_map(TOY).renames()
    real_tests = set(collect_tests(out / "tests"))
    assert len(real_tests) == len(collect_tests(TOY / "tests"))
    for old, new in zip(before.facts, after.facts, strict=True):
        assert new.test_ids == [rename(t, renames) for t in old.test_ids]
        assert set(new.test_ids) <= real_tests
        assert new.evidence == [{"path": "tallix/__main__.py"}]
    # Goal-implied facts still never reach a spec input.
    assert {f.id for f in after.spec_inputs().facts}.isdisjoint({"F-012", "F-013"})
    by_id = {f.id: f for f in after.facts}
    assert by_id["F-008"].example == {
        "input": "extract --out out.csv",
        "expected": "extracted 2 orders",
    }
    assert by_id["F-003"].example["expected"] == "A1\\tAna\\t5.00\\tpending"


# --- failures store nothing --------------------------------------------------------


def assert_rejected(root: Path, data: dict, store: Store, complaint: str) -> None:
    with pytest.raises(ObfuscationError, match=complaint):
        obfuscate_task(root, ObfuscationMap.model_validate(data), store, LocalSandbox)
    assert not (store.root / STAGE).exists() or list((store.root / STAGE).iterdir()) == []


def test_a_forgotten_inflection_blocks_the_task(tmp_path, store):
    data = load_map(TOY).model_dump()
    del data["commands"]["exporting"]
    assert_rejected(TOY, data, store, "'exporting' survives in facts.jsonl")
    # ... unless the map says the word is a coincidence.
    transform_task(TOY, tmp_path, ObfuscationMap.model_validate(data))
    assert leftovers(tmp_path, ObfuscationMap.model_validate(data)) != []
    data["allow"] = ["exporting"]
    assert leftovers(tmp_path, ObfuscationMap.model_validate(data)) == []


def tiny_task(root: Path) -> Path:
    """A one-test task whose reference leans on argparse's ``add_argument``."""
    (root / "reference").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "reference" / "shop.py").write_text(
        "import argparse\n\n\ndef parse(argv):\n    p = argparse.ArgumentParser()\n"
        "    p.add_argument('--basket')\n    return p.parse_args(argv).basket\n"
    )
    (root / "tests" / "test_shop.py").write_text(
        "import os\nimport sys\n\nsys.path.insert(0, os.environ['HIPPO_WORKSPACE'])\n\n\n"
        "def test_parse():\n    import shop\n\n    assert shop.parse(['--basket', 'b1']) == 'b1'\n"
    )
    cmd = "python -m pytest {tests_dir} -q -p no:cacheprovider --junitxml={junit}"
    (root / "task.yaml").write_text(yaml.safe_dump({"id": "tiny_shop", "test_cmd": cmd}))
    goal = {"id": "G-1", "statement": "Read a basket.", "success_metric": "m", "rationale": "r"}
    (root / "goals.json").write_text(json.dumps([goal]))
    fact = {
        "id": "F-001",
        "category": "functional",
        "priority": "must",
        "statement": "`--basket` names the basket.",
        "test_ids": ["test_shop.py::test_parse"],
        "goal_ids": ["G-1"],
    }
    (root / "facts.jsonl").write_text(json.dumps(fact) + "\n")
    (root / "interface.md").write_text("`shop --basket NAME`\n")
    return root


def test_a_rename_that_breaks_the_reference_blocks_the_task(tmp_path, store):
    root = tiny_task(tmp_path / "tiny")
    # "add" is also argparse's add_argument, so the renamed reference crashes.
    assert_rejected(root, {"commands": {"add": "enlist"}}, store, "passes 0 of 1 renamed tests")
    # A harmless rename of the same task goes through.
    out = obfuscate_task(
        root, parse_map({"domain_nouns": {"basket": "hamper"}}), store, LocalSandbox
    )
    assert load_task(out).facts[0].statement == "`--hamper` names the hamper."


def test_a_target_the_task_already_uses_is_rejected(store):
    assert_rejected(TOY, {"domain_nouns": {"customer": "status"}}, store, "already occurs")


def test_obfuscated_task_dir_needs_a_map_and_a_stored_result(tmp_path, store):
    with pytest.raises(FileNotFoundError, match="hippo obfuscate"):
        obfuscated_task_dir(TOY, store)
    with pytest.raises(FileNotFoundError, match="hippo obfuscate"):
        obfuscated_task_dir(toy_copy(tmp_path, with_map=False), store)


# --- change requests ---------------------------------------------------------------


def test_change_requests_are_renamed_with_the_task(tmp_path):
    root = toy_copy(tmp_path)
    cr = root / "changes" / "CR-1"
    (cr / "tests").mkdir(parents=True)
    (cr / "reference_overlay" / "ordex").mkdir(parents=True)
    meta = {
        "id": "CR-1",
        "text": "Export must also write the customer count.",
        "changed_fact_ids": ["F-008"],
        "removed_test_ids": ["test_ordex.py::test_export_prints_count"],
    }
    (cr / "cr.yaml").write_text(yaml.safe_dump(meta))
    fact = load_task(root).facts[7].model_copy(update={"test_ids": ["test_ordex_cr.py::test_n"]})
    (cr / "facts.jsonl").write_text(fact.model_dump_json() + "\n")
    (cr / "tests" / "test_ordex_cr.py").write_text("def test_n():\n    assert 'customer'\n")
    (cr / "reference_overlay" / "ordex" / "count.py").write_text("CUSTOMER_COUNT = 0\n")
    out = tmp_path / "out"
    out.mkdir()
    transform_task(root, out, load_map(root))

    assert leftovers(out, load_map(root)) == []
    got = {c.id: c for c in list_change_requests(out)}["CR-1"]  # the toy also ships cr1
    assert got.id == "CR-1" and got.meta.changed_fact_ids == ["F-008"]
    assert got.text == "Extract must also write the client count."
    assert got.meta.removed_test_ids == ["test_tallix.py::test_extract_prints_count"]
    assert got.facts[0].test_ids == ["test_tallix_cr.py::test_n"]
    assert (got.tests_dir / "test_tallix_cr.py").read_text().endswith("assert 'client'\n")
    assert (got.overlay_dir / "tallix" / "count.py").read_text() == "CLIENT_COUNT = 0\n"


# --- the model-proposed map --------------------------------------------------------


def test_proposed_map_matches_and_never_shows_goal_implied_facts(tmp_path, store):
    root = toy_copy(tmp_path, with_map=False)
    llm = MockLLM()
    ref = ModelRef(provider="mock", model=f"obfmap:{TOY / MAP_YAML}")
    omap, cost = propose_map(load_task(root), ref, llm, store, max_cost_usd=1, echo=lambda _: None)
    assert omap.renames() == load_map(TOY).renames()
    assert cost == 0.0
    (request,) = llm.requests
    sent = request["system"] + json.dumps(request["messages"])
    task = load_task(root)
    assert task.facts[0].statement.split(" with ")[0] in request["messages"][0]["content"]
    for fact in task.facts:
        if fact.goal_implied:
            assert fact.statement not in sent
    assert "def cmd_export" not in sent and "HIPPO_WORKSPACE" not in sent
    # Written where load_map finds it; a second proposal is served from the store.
    write_map_yaml(root, omap)
    assert load_map(root) == omap
    propose_map(load_task(root), ref, llm, store, max_cost_usd=1, echo=lambda _: None)
    assert len(llm.requests) == 1


def test_bad_proposal_is_rejected(tmp_path, store):
    bad = tmp_path / "bad.yaml"
    bad.write_text(yaml.safe_dump({"project": {"ordex": "json"}}))
    ref = ModelRef(provider="mock", model=f"obfmap:{bad}")
    with pytest.raises(MapError, match="stdlib"):
        propose_map(load_task(TOY), ref, MockLLM(), store, max_cost_usd=1)


def test_proposal_stops_before_overspending(store):
    llm = MockLLM()
    ref = ModelRef(provider="anthropic", model="claude-haiku-5-5")
    with pytest.raises(BudgetExceeded):
        propose_map(load_task(TOY), ref, llm, store, max_cost_usd=0.00001)
    assert llm.requests == []


# --- the command -------------------------------------------------------------------


def test_cli_estimate_makes_no_calls_and_writes_nothing(tmp_path):
    runner = CliRunner()
    args = ["--store", str(tmp_path / "artifacts"), "--estimate"]
    res = runner.invoke(app, ["obfuscate", str(TOY), *args])
    assert res.exit_code == 0 and "$0.00" in res.output

    root = toy_copy(tmp_path, with_map=False)
    res = runner.invoke(app, ["obfuscate", str(root), *args])
    assert res.exit_code != 0 and "--provider and --model" in res.output
    model = ["--provider", "anthropic", "--model", "claude-haiku-5-5"]
    res = runner.invoke(app, ["obfuscate", str(root), *model, *args])
    assert res.exit_code == 0 and "worst case $0.00" in res.output
    assert not (root / MAP_YAML).exists()
    assert not (tmp_path / "artifacts").exists()
