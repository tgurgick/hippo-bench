"""Hidden black-box tests for stockroom change request cr1.

Discontinued SKUs, and a required note on forced picks. The build under test is located
through the HIPPO_WORKSPACE environment variable.
"""

import json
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
            [sys.executable, "-m", "stockroom", *args],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )

    return _run


@pytest.fixture
def stocked(run):
    """AB-1 with 3 on hand, at its reorder point."""
    assert run("receive", "--sku", "AB-1", "--qty", "3").returncode == 0
    assert run("set-reorder", "--sku", "AB-1", "--point", "5", "--qty", "10").returncode == 0
    return run


def snapshot(run):
    return (run("stock").stdout, run("audit").stdout)


# --- F-008 (changed) forced picks need a note -----------------------------------


@pytest.mark.parametrize("note", [None, "", "   "])
def test_forced_pick_without_note_rejected(stocked, note):
    before = snapshot(stocked)
    extra = [] if note is None else ["--note", note]
    res = stocked("pick", "--sku", "AB-1", "--qty", "5", "--force", *extra)
    assert res.returncode == 2
    assert "note required" in res.stderr
    assert snapshot(stocked) == before


def test_forced_pick_with_note_goes_negative(stocked):
    res = stocked("pick", "--sku", "AB-1", "--qty", "5", "--force", "--note", "owed to Brightwell")
    assert res.returncode == 0
    assert stocked("stock").stdout == "AB-1\t-2\n"
    assert stocked("audit").stdout.splitlines()[-1] == "2\tpick\tAB-1\t-5\t-2\towed to Brightwell"


# --- F-025 the discontinue command ------------------------------------------------


def test_discontinue_sets_flag_in_state(stocked, tmp_path):
    assert stocked("discontinue", "--sku", "AB-1").returncode == 0
    state = json.loads((tmp_path / "stockroom.json").read_text())
    assert state["skus"]["AB-1"]["discontinued"] is True
    assert state["skus"]["AB-1"]["on_hand"] == 3


def test_discontinue_undo(stocked, tmp_path):
    stocked("discontinue", "--sku", "AB-1")
    assert stocked("discontinue", "--sku", "AB-1", "--undo").returncode == 0
    state = json.loads((tmp_path / "stockroom.json").read_text())
    assert state["skus"]["AB-1"]["discontinued"] is False
    assert stocked("receive", "--sku", "AB-1", "--qty", "2").returncode == 0
    assert stocked("stock").stdout == "AB-1\t5\n"


def test_discontinue_unknown_sku(stocked):
    res = stocked("discontinue", "--sku", "ZZ-9")
    assert res.returncode == 2
    assert "unknown sku" in res.stderr
    assert stocked("stock").stdout == "AB-1\t3\n"


# --- F-026 what a discontinued SKU can and cannot do --------------------------------


def test_discontinued_sku_refuses_receipts(stocked):
    stocked("discontinue", "--sku", "AB-1")
    before = snapshot(stocked)
    res = stocked("receive", "--sku", "AB-1", "--qty", "2")
    assert res.returncode == 3
    assert "discontinued" in res.stderr
    assert snapshot(stocked) == before


def test_discontinued_sku_can_still_be_picked_and_adjusted(stocked):
    stocked("discontinue", "--sku", "AB-1")
    assert stocked("pick", "--sku", "AB-1", "--qty", "1").returncode == 0
    assert stocked("adjust", "--sku", "AB-1", "--to", "1", "--reason", "one broken").returncode == 0
    assert stocked("stock").stdout == "AB-1\t1\n"


# --- F-027 the reorder report ---------------------------------------------------------


def test_discontinued_sku_left_off_reorder(stocked):
    stocked("receive", "--sku", "CD-2", "--qty", "1")
    stocked("set-reorder", "--sku", "CD-2", "--point", "1", "--qty", "6")
    stocked("discontinue", "--sku", "AB-1")
    assert stocked("reorder").stdout == "CD-2\t1\t1\t6\n"
    assert [line["sku"] for line in json.loads(stocked("reorder", "--json").stdout)] == ["CD-2"]
    stocked("discontinue", "--sku", "AB-1", "--undo")
    assert stocked("reorder").stdout == "AB-1\t3\t5\t10\nCD-2\t1\t1\t6\n"


# --- F-028 state files from before the change -------------------------------------------


def test_state_file_without_flag_still_works(run, tmp_path):
    old = {
        "version": 1,
        "skus": {"AB-1": {"on_hand": 2, "reorder_point": 5, "reorder_qty": 10}},
        "audit": [
            {"seq": 1, "action": "receive", "sku": "AB-1", "delta": 2, "on_hand": 2, "note": ""}
        ],
    }
    (tmp_path / "stockroom.json").write_text(json.dumps(old))
    assert run("reorder").stdout == "AB-1\t2\t5\t10\n"
    assert run("receive", "--sku", "AB-1", "--qty", "1").returncode == 0
    assert run("stock").stdout == "AB-1\t3\n"
