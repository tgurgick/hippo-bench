"""Hidden black-box tests for logsift change request cr1 (skipped lines are not a clean run)."""

import json
import os
import subprocess
import sys

import pytest

WORKSPACE = os.environ["HIPPO_WORKSPACE"]
TRUNCATED = '{"ts": "2024-05-01T12:00:02", "level": "info", "msg": "trunca'


def rec(second, msg):
    return json.dumps({"ts": f"2024-05-01T12:00:{second:02d}", "level": "info", "msg": msg})


@pytest.fixture
def run(tmp_path):
    def _run(*args):
        env = {**os.environ, "PYTHONPATH": WORKSPACE, "PYTHONDONTWRITEBYTECODE": "1"}
        return subprocess.run(
            [sys.executable, "-m", "logsift", *args],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )

    return _run


@pytest.fixture
def dirty(tmp_path):
    """a.log with two malformed lines, b.log with none, c.log with one."""
    (tmp_path / "a.log").write_text("\n".join([rec(1, "a"), TRUNCATED, "nope", rec(3, "c")]) + "\n")
    (tmp_path / "b.log").write_text(rec(4, "d") + "\n")
    (tmp_path / "c.log").write_text("\n".join(["[1, 2", rec(5, "e")]) + "\n")
    return ["a.log", "b.log", "c.log"]


def msgs(res):
    return [json.loads(line)["msg"] for line in res.stdout.splitlines()]


def test_skipped_lines_exit_three(run, dirty):
    res = run("filter", *dirty)
    assert res.returncode == 3
    assert msgs(res) == ["a", "c", "d", "e"]
    res = run("count", "--by", "level", "a.log")
    assert res.returncode == 3
    assert res.stdout.splitlines() == ["info\t2"]


def test_clean_run_still_exits_zero(run, dirty):
    res = run("filter", "b.log")
    assert res.returncode == 0
    assert res.stderr == ""
    assert msgs(res) == ["d"]


def test_summary_names_each_file(run, dirty):
    res = run("filter", *dirty)
    assert res.stderr.splitlines() == [
        "malformed lines skipped in a.log: 2",
        "malformed lines skipped in c.log: 1",
    ]


def test_ignore_malformed_is_silent(run, dirty):
    res = run("filter", "--ignore-malformed", *dirty)
    assert res.returncode == 0
    assert res.stderr == ""
    assert msgs(res) == ["a", "c", "d", "e"]
    res = run("count", "--by", "level", "--ignore-malformed", *dirty)
    assert res.returncode == 0
    assert res.stderr == ""
    assert res.stdout.splitlines() == ["info\t4"]
