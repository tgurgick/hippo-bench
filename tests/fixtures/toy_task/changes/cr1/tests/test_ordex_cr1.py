"""Hidden black-box tests for change request cr1. They only ever run `python -m ordex`.

The build under test is located through the HIPPO_WORKSPACE environment variable.
"""

import csv
import os
import subprocess
import sys

import pytest

WORKSPACE = os.environ["HIPPO_WORKSPACE"]


@pytest.fixture
def run(tmp_path):
    def _run(*args):
        env = {**os.environ, "PYTHONPATH": WORKSPACE, "PYTHONDONTWRITEBYTECODE": "1"}
        return subprocess.run(
            [sys.executable, "-m", "ordex", *args],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )

    return _run


def add(run, id, status=None):
    args = ["add", "--id", id, "--customer", "Ana", "--amount=5"]
    return run(*args, *(["--status", status] if status else []))


def exported_ids(path):
    with open(path, newline="", encoding="utf-8") as f:
        return [row[0] for row in csv.reader(f)][1:]


# --- F-005 (changed) cancelled is an allowed status -----------------------------


def test_cancelled_status_accepted(run):
    assert add(run, "A1", status="cancelled").returncode == 0
    assert run("list").stdout.strip().endswith("\tcancelled")


# --- F-010 (changed) nothing to export is a failure -----------------------------


def test_empty_export_fails(run, tmp_path):
    res = run("export", "--out", "out.csv")
    assert res.returncode == 1
    assert "nothing to export" in res.stderr
    assert not (tmp_path / "out.csv").exists()


def test_empty_export_keeps_existing_file(run, tmp_path):
    add(run, "A1")
    out = tmp_path / "out.csv"
    out.write_text("id,customer,amount,status\nOLD,Keep,1.00,paid\n")
    res = run("export", "--out", "out.csv", "--status", "refunded")
    assert res.returncode == 1
    assert out.read_text() == "id,customer,amount,status\nOLD,Keep,1.00,paid\n"


# --- F-014 (new) cancelled orders stay out of exports ---------------------------


def test_export_skips_cancelled(run, tmp_path):
    add(run, "A1")
    add(run, "A2", status="cancelled")
    add(run, "A3", status="paid")
    assert run("export", "--out", "out.csv").returncode == 0
    assert exported_ids(tmp_path / "out.csv") == ["A1", "A3"]


def test_export_status_cancelled(run, tmp_path):
    add(run, "A1")
    add(run, "A2", status="cancelled")
    assert run("export", "--out", "out.csv", "--status", "cancelled").returncode == 0
    assert exported_ids(tmp_path / "out.csv") == ["A2"]
