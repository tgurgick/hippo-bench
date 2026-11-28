import shutil
import subprocess
from pathlib import Path

import pytest
from conftest import TOY
from pydantic import ValidationError

from hippo.grade.grader import parse_junit
from hippo.sandbox.local import LocalSandbox
from hippo.sources.base import read_meta
from hippo.sources.prdbench import PRDBenchSource
from hippo.sources.repo import RepoSource
from hippo.sources.testscan import collect_tests, whitebox_files
from hippo.sources.validate import validate_reference
from hippo.tasks import resolve_task

TEST_CMD = "python -m pytest {tests_dir} -q -p no:cacheprovider --junitxml={junit}"


def make_repo(tmp_path: Path) -> tuple[Path, str]:
    """A git repo laid out like a real project: ordex/ beside tests/."""
    repo = tmp_path / "upstream"
    shutil.copytree(TOY / "reference", repo, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(TOY / "tests", repo / "tests", ignore=shutil.ignore_patterns("__pycache__"))

    def git(*args: str) -> str:
        cmd = ["git", "-c", "user.name=t", "-c", "user.email=t@localhost", *args]
        return subprocess.run(cmd, cwd=repo, check=True, capture_output=True, text=True).stdout

    git("init", "-q")
    git("add", "-A")
    git("commit", "-q", "-m", "init")
    return repo, git("rev-parse", "HEAD").strip()


def source(repo: Path, commit: str, **kw) -> RepoSource:
    fields = {
        "id": "ordex",
        "repo_url": str(repo),
        "commit": commit,
        "test_cmd": TEST_CMD,
        "hidden_test_paths": ["tests/"],
        **kw,
    }
    return RepoSource.model_validate(fields)


@pytest.fixture
def ingested(tmp_path) -> Path:
    repo, commit = make_repo(tmp_path)
    return source(repo, commit).ingest(tmp_path / "tasks")


def test_repo_ingest_splits_reference_from_hidden_tests(ingested):
    assert (ingested / "reference" / "ordex" / "__main__.py").exists()
    assert (ingested / "tests" / "test_ordex.py").exists()
    assert not (ingested / "reference" / "tests").exists()
    assert not list(ingested.rglob(".git"))
    meta = read_meta(ingested)
    assert meta.source == "repo" and len(meta.commit) == 40
    assert meta.facts_approved is False
    assert meta.whitebox_tests == []
    assert len(collect_tests(ingested / "tests")) == 21


def test_ingest_requires_a_pinned_commit(tmp_path):
    repo, _ = make_repo(tmp_path)
    with pytest.raises(ValidationError):
        source(repo, "main")


def test_ingest_fails_on_missing_hidden_path(tmp_path):
    repo, commit = make_repo(tmp_path)
    with pytest.raises(FileNotFoundError):
        source(repo, commit, hidden_test_paths=["spec/"]).ingest(tmp_path / "tasks")
    assert not (tmp_path / "tasks" / "ordex").exists()


def test_whitebox_tests_are_tagged(ingested):
    (ingested / "tests" / "test_inner.py").write_text(
        "from ordex.__main__ import main\n\n\ndef test_x():\n    assert main\n"
    )
    assert whitebox_files(ingested / "tests", ingested / "reference") == ["test_inner.py"]


def test_collect_tests_handles_classes_and_rejects_name_clashes(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "test_x.py").write_text(
        "import unittest\n\n\ndef test_top(): pass\n\n\ndef helper(): pass\n\n\n"
        "class TestC:\n    def test_m(self): pass\n\n\n"
        "class Legacy(unittest.TestCase):\n    def test_u(self): pass\n"
    )
    assert collect_tests(tmp_path) == [
        "test_x.py::test_top",
        "test_x.py::TestC::test_m",
        "test_x.py::Legacy::test_u",
    ]
    (tmp_path / "b").mkdir()
    (tmp_path / "b" / "test_x.py").write_text("def test_other(): pass\n")
    with pytest.raises(ValueError, match="collide"):
        collect_tests(tmp_path)


def test_junit_ids_match_collected_ids():
    xml = """<testsuite>
      <testcase classname="tests.sub.test_x" name="test_top"/>
      <testcase classname="tests.sub.test_x.TestC" name="test_m[a]"/>
      <testcase classname="tests.sub.test_x.TestC" name="test_m[b]"><failure/></testcase>
      <testcase classname="tests.sub.test_x.TestC" name="test_m[c]"/>
    </testsuite>"""
    assert parse_junit(xml) == {"test_x.py::test_top": "pass", "test_x.py::TestC::test_m": "fail"}


def test_reference_validation_passes_and_detects_a_broken_reference(ingested):
    sandbox = LocalSandbox()
    try:
        report = validate_reference(ingested, sandbox)
    finally:
        sandbox.close()
    assert report["ok"] and report["passed"] == 21
    assert read_meta(ingested).reference_passes is True

    main = ingested / "reference" / "ordex" / "__main__.py"
    main.write_text("raise SystemExit(3)\n")
    sandbox = LocalSandbox()
    try:
        report = validate_reference(ingested, sandbox)
    finally:
        sandbox.close()
    assert not report["ok"] and report["not_passing"]
    assert read_meta(ingested).reference_passes is False


def test_prdbench_source_refuses_with_the_reason(tmp_path):
    with pytest.raises(NotImplementedError, match="no reference implementations"):
        PRDBenchSource("1").ingest(tmp_path)


def test_unapproved_task_cannot_enter_an_experiment(ingested):
    with pytest.raises(ValueError, match="no approved facts"):
        resolve_task("repo:ordex", ingested.parent)
    with pytest.raises(FileNotFoundError):
        resolve_task("repo:nope", ingested.parent)
