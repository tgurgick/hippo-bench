"""Hidden black-box tests for stockroom. They only ever run `python -m stockroom`.

The build under test is located through the HIPPO_WORKSPACE environment variable.
"""

import json
import os
import resource
import subprocess
import sys

import pytest

WORKSPACE = os.environ["HIPPO_WORKSPACE"]


@pytest.fixture
def run(tmp_path):
    def _run(*args, state=None, max_file_bytes=None):
        cmd = [sys.executable, "-m", "stockroom"]
        if state is not None:
            cmd += ["--state", str(state)]
        env = {**os.environ, "PYTHONPATH": WORKSPACE, "PYTHONDONTWRITEBYTECODE": "1"}

        def cap_file_size():
            # Stands in for a crash or a full disk: no file can grow past the cap.
            resource.setrlimit(resource.RLIMIT_FSIZE, (max_file_bytes, max_file_bytes))

        return subprocess.run(
            [*cmd, *args],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            preexec_fn=cap_file_size if max_file_bytes else None,
        )

    return _run


def receive(run, sku, qty, note=None):
    args = ["receive", "--sku", sku, f"--qty={qty}"]
    return run(*args, *(["--note", note] if note is not None else []))


def lines(res):
    assert res.returncode == 0, res.stderr
    return res.stdout.splitlines()


def seed(path, stock, reorder=None):
    """Write a state file in the documented layout: one receipt per SKU."""
    skus, audit = {}, []
    for seq, (sku, qty) in enumerate(sorted(stock.items()), 1):
        point, pack = (reorder or {}).get(sku, (None, None))
        skus[sku] = {"on_hand": qty, "reorder_point": point, "reorder_qty": pack}
        audit.append(
            {"seq": seq, "action": "receive", "sku": sku, "delta": qty, "on_hand": qty, "note": ""}
        )
    path.write_text(json.dumps({"version": 1, "skus": skus, "audit": audit}, indent=2))


# --- F-001 invocation ---------------------------------------------------------


def test_default_state_in_cwd(run, tmp_path):
    assert receive(run, "AB-1", 5).returncode == 0
    assert (tmp_path / "stockroom.json").exists()


def test_state_option(run, tmp_path):
    other = tmp_path / "depot" / "north.json"
    other.parent.mkdir()
    assert run("receive", "--sku", "AB-1", "--qty", "5", state=other).returncode == 0
    assert lines(run("stock", state=other)) == ["AB-1\t5"]
    assert not (tmp_path / "stockroom.json").exists()


# --- F-002 exit codes ---------------------------------------------------------


def test_unknown_command_is_usage_error(run):
    res = run("teleport")
    assert res.returncode == 2
    assert res.stderr.strip()


# --- F-003 state file layout --------------------------------------------------


def test_state_file_layout(run, tmp_path):
    receive(run, "AB-1", 5, note="dock 2")
    state = json.loads((tmp_path / "stockroom.json").read_text())
    assert state["version"] == 1
    item = state["skus"]["AB-1"]
    assert (item["on_hand"], item["reorder_point"], item["reorder_qty"]) == (5, None, None)
    assert state["audit"] == [
        {"seq": 1, "action": "receive", "sku": "AB-1", "delta": 5, "on_hand": 5, "note": "dock 2"}
    ]


# --- F-004 output line formats ------------------------------------------------


def test_stock_line_format(run, tmp_path):
    seed(tmp_path / "stockroom.json", {"AB-1": 12})
    assert run("stock").stdout == "AB-1\t12\n"


def test_audit_line_format(run, tmp_path):
    seed(tmp_path / "stockroom.json", {"AB-1": 12})
    assert run("audit").stdout == "1\treceive\tAB-1\t12\t12\t\n"


# --- F-005 receive ------------------------------------------------------------


def test_receive_creates_then_adds(run):
    receive(run, "AB-1", 5)
    assert lines(run("stock")) == ["AB-1\t5"]
    receive(run, "AB-1", 7)
    assert lines(run("stock")) == ["AB-1\t12"]


# --- F-006 pick ---------------------------------------------------------------


def test_pick_reduces_stock(run):
    receive(run, "AB-1", 10)
    assert run("pick", "--sku", "AB-1", "--qty", "4").returncode == 0
    assert lines(run("stock")) == ["AB-1\t6"]
    assert run("pick", "--sku", "AB-1", "--qty", "6").returncode == 0
    assert lines(run("stock")) == ["AB-1\t0"]


# --- F-007 a pick cannot take more than is there -------------------------------


def test_pick_over_stock_refused(run):
    receive(run, "AB-1", 3)
    res = run("pick", "--sku", "AB-1", "--qty", "4")
    assert res.returncode == 3
    assert "insufficient stock" in res.stderr


def test_refused_pick_leaves_state_unchanged(run):
    receive(run, "AB-1", 3)
    before = (run("stock").stdout, run("audit").stdout)
    run("pick", "--sku", "AB-1", "--qty", "4")
    assert (run("stock").stdout, run("audit").stdout) == before


# --- F-008 forced picks ------------------------------------------------------


def test_forced_pick_goes_negative(run):
    receive(run, "AB-1", 3)
    assert run("pick", "--sku", "AB-1", "--qty", "5", "--force").returncode == 0
    assert lines(run("stock")) == ["AB-1\t-2"]


# --- F-009 unknown SKUs --------------------------------------------------------


def test_pick_unknown_sku(run):
    receive(run, "AB-1", 3)
    res = run("pick", "--sku", "ZZ-9", "--qty", "1")
    assert res.returncode == 2
    assert "unknown sku" in res.stderr


def test_adjust_unknown_sku(run):
    receive(run, "AB-1", 3)
    res = run("adjust", "--sku", "ZZ-9", "--to", "4", "--reason", "stocktake")
    assert res.returncode == 2
    assert "unknown sku" in res.stderr
    assert lines(run("stock")) == ["AB-1\t3"]


# --- F-010 quantities ----------------------------------------------------------


@pytest.mark.parametrize("command", ["receive", "pick"])
def test_zero_quantity_rejected(run, command):
    receive(run, "AB-1", 3)
    res = run(command, "--sku", "AB-1", "--qty=0")
    assert res.returncode == 2
    assert "invalid quantity" in res.stderr
    assert lines(run("audit")) == ["1\treceive\tAB-1\t3\t3\t"]


@pytest.mark.parametrize("qty", ["1.5", "-2", "ten"])
def test_non_whole_quantity_rejected(run, qty):
    receive(run, "AB-1", 3)
    res = run("receive", "--sku", "AB-1", f"--qty={qty}")
    assert res.returncode == 2
    assert "invalid quantity" in res.stderr
    assert lines(run("stock")) == ["AB-1\t3"]


# --- F-011 adjust --------------------------------------------------------------


def test_adjust_sets_count(run):
    receive(run, "AB-1", 10)
    assert run("adjust", "--sku", "AB-1", "--to", "8", "--reason", "two damaged").returncode == 0
    assert lines(run("stock")) == ["AB-1\t8"]
    assert run("adjust", "--sku", "AB-1", "--to", "0", "--reason", "written off").returncode == 0
    assert lines(run("stock")) == ["AB-1\t0"]


# --- F-012 audit trail ---------------------------------------------------------


def test_audit_records_each_change(run):
    receive(run, "AB-1", 10, note="PO 7731")
    run("pick", "--sku", "AB-1", "--qty", "4", "--note", "order 5520")
    receive(run, "CD-2", 6)
    run("adjust", "--sku", "AB-1", "--to", "9", "--reason", "found three behind rack")
    assert lines(run("audit")) == [
        "1\treceive\tAB-1\t10\t10\tPO 7731",
        "2\tpick\tAB-1\t-4\t6\torder 5520",
        "3\treceive\tCD-2\t6\t6\t",
        "4\tadjust\tAB-1\t3\t9\tfound three behind rack",
    ]


def test_audit_deltas_add_up_to_stock(run):
    receive(run, "AB-1", 10)
    run("pick", "--sku", "AB-1", "--qty", "12", "--force", "--note", "promised to Brightwell")
    run("adjust", "--sku", "AB-1", "--to", "4", "--reason", "recount")
    receive(run, "AB-1", 1)
    deltas = [int(line.split("\t")[3]) for line in lines(run("audit"))]
    assert deltas == [10, -12, 6, 1]
    assert lines(run("stock")) == [f"AB-1\t{sum(deltas)}"]


# --- F-013 audit filter --------------------------------------------------------


def test_audit_sku_filter(run):
    receive(run, "AB-1", 10)
    receive(run, "CD-2", 6)
    run("pick", "--sku", "AB-1", "--qty", "1")
    assert lines(run("audit", "--sku", "AB-1")) == [
        "1\treceive\tAB-1\t10\t10\t",
        "3\tpick\tAB-1\t-1\t9\t",
    ]


# --- F-014 a count that confirms the number -------------------------------------


def test_adjust_same_count_still_audited(run):
    receive(run, "AB-1", 10)
    assert run("adjust", "--sku", "AB-1", "--to", "10", "--reason", "cycle count").returncode == 0
    assert lines(run("audit"))[-1] == "2\tadjust\tAB-1\t0\t10\tcycle count"


# --- F-015 which SKUs are on the reorder report ---------------------------------


def test_reorder_lists_low_stock(run, tmp_path):
    seed(
        tmp_path / "stockroom.json",
        {"AB-1": 2, "CD-2": 40, "EF-3": 0, "GH-4": 1},
        reorder={"EF-3": (5, 10), "AB-1": (5, 10), "CD-2": (5, 10)},
    )
    assert lines(run("reorder")) == ["AB-1\t2\t5\t10", "EF-3\t0\t5\t10"]


def test_reorder_includes_sku_at_its_point(run):
    receive(run, "AB-1", 6)
    run("set-reorder", "--sku", "AB-1", "--point", "5", "--qty", "10")
    assert lines(run("reorder")) == []
    run("pick", "--sku", "AB-1", "--qty", "1")
    assert lines(run("reorder")) == ["AB-1\t5\t5\t10"]


# --- F-016 how much to order ----------------------------------------------------


def test_order_qty_one_pack(run):
    receive(run, "AB-1", 2)
    run("set-reorder", "--sku", "AB-1", "--point", "5", "--qty", "4")
    assert lines(run("reorder")) == ["AB-1\t2\t5\t4"]


def test_order_qty_whole_packs(run):
    receive(run, "AB-1", 1)
    run("set-reorder", "--sku", "AB-1", "--point", "5", "--qty", "4")
    # One pack would only reach 5, which is still at the reorder point.
    assert lines(run("reorder")) == ["AB-1\t1\t5\t8"]


def test_order_qty_covers_backorder(run):
    receive(run, "AB-1", 2)
    run("set-reorder", "--sku", "AB-1", "--point", "5", "--qty", "4")
    run("pick", "--sku", "AB-1", "--qty", "5", "--force", "--note", "promised to Brightwell")
    assert lines(run("reorder")) == ["AB-1\t-3\t5\t12"]


# --- F-017 reorder as JSON ------------------------------------------------------


def test_reorder_json(run, tmp_path):
    seed(tmp_path / "stockroom.json", {"AB-1": 2, "CD-2": 9}, reorder={"AB-1": (2, 6)})
    res = run("reorder", "--json")
    assert res.returncode == 0
    assert json.loads(res.stdout) == [
        {"sku": "AB-1", "on_hand": 2, "reorder_point": 2, "order_qty": 6}
    ]
    run("pick", "--sku", "AB-1", "--qty", "2")
    run("adjust", "--sku", "AB-1", "--to", "30", "--reason", "pallet found")
    assert json.loads(run("reorder", "--json").stdout) == []


# --- F-018 reports before anything has been saved ---------------------------------


def test_reports_without_state_file(run, tmp_path):
    for command in ("stock", "reorder", "audit"):
        res = run(command)
        assert (res.returncode, res.stdout) == (0, "")
    assert not (tmp_path / "stockroom.json").exists()


# --- F-019 stock listing ----------------------------------------------------------


def test_stock_sorted_by_sku(run):
    for sku in ("MN-7", "AB-1", "ZZ-9", "CD-2"):
        receive(run, sku, 1)
    assert lines(run("stock")) == ["AB-1\t1", "CD-2\t1", "MN-7\t1", "ZZ-9\t1"]


def test_stock_single_sku(run, tmp_path):
    seed(tmp_path / "stockroom.json", {"AB-1": 2, "CD-2": 9})
    assert lines(run("stock", "--sku", "CD-2")) == ["CD-2\t9"]


# --- F-020 delivery files ---------------------------------------------------------


def test_receive_from_file(run, tmp_path):
    receive(run, "AB-1", 1)
    (tmp_path / "delivery.csv").write_text("sku,qty,note\nCD-2,6,PO 7731\nAB-1,4,PO 7731\n")
    assert run("receive", "--from", "delivery.csv").returncode == 0
    assert lines(run("stock")) == ["AB-1\t5", "CD-2\t6"]
    assert lines(run("audit"))[1:] == [
        "2\treceive\tCD-2\t6\t6\tPO 7731",
        "3\treceive\tAB-1\t4\t5\tPO 7731",
    ]


# --- F-021 a bad row in a delivery file --------------------------------------------


def test_delivery_bad_row_names_line(run, tmp_path):
    (tmp_path / "delivery.csv").write_text("sku,qty,note\nCD-2,6,\nAB-1,four,\nEF-3,2,\n")
    res = run("receive", "--from", "delivery.csv")
    assert res.returncode == 2
    assert "line 3" in res.stderr


# --- F-022 (goal-implied) an interrupted write keeps the previous state -------------


def test_interrupted_write_keeps_previous_state(run, tmp_path):
    state_file = tmp_path / "stockroom.json"
    seed(state_file, {f"SKU-{n:04d}": 10 + n for n in range(400)})
    assert state_file.stat().st_size > 20_000
    before = run("stock").stdout
    res = run("receive", "--sku", "SKU-0001", "--qty", "5", max_file_bytes=4096)
    assert res.returncode != 0
    assert len(before.splitlines()) == 400
    assert run("stock").stdout == before


# --- F-023 (goal-implied) a damaged state file is never overwritten -----------------


def damage(tmp_path):
    """Leave half a state file behind, as a crash in some other program might."""
    state_file = tmp_path / "stockroom.json"
    seed(state_file, {"AB-1": 12, "CD-2": 9})
    state_file.write_text(state_file.read_text()[:150])
    return state_file


def test_damaged_state_is_not_overwritten(run, tmp_path):
    state_file = damage(tmp_path)
    remains = state_file.read_bytes()
    res = receive(run, "AB-1", 5)
    assert res.returncode != 0
    assert state_file.read_bytes() == remains


def test_damaged_state_fails_reports(run, tmp_path):
    state_file = damage(tmp_path)
    remains = state_file.read_bytes()
    res = run("stock")
    assert res.returncode != 0
    assert res.stderr.strip()
    assert state_file.read_bytes() == remains


# --- F-024 (goal-implied) a delivery file is applied whole or not at all ------------


def test_bad_delivery_applies_nothing(run, tmp_path):
    receive(run, "AB-1", 1)
    before = (run("stock").stdout, run("audit").stdout)
    (tmp_path / "delivery.csv").write_text("sku,qty,note\nCD-2,6,\nAB-1,4,\nEF-3,-2,\n")
    assert run("receive", "--from", "delivery.csv").returncode != 0
    assert (run("stock").stdout, run("audit").stdout) == before
