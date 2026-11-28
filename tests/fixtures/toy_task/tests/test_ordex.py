"""Hidden black-box tests for the toy task. They only ever run `python -m ordex`.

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
    def _run(*args, store=None):
        cmd = [sys.executable, "-m", "ordex"]
        if store is not None:
            cmd += ["--store", str(store)]
        env = {**os.environ, "PYTHONPATH": WORKSPACE, "PYTHONDONTWRITEBYTECODE": "1"}
        return subprocess.run(
            [*cmd, *args], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30
        )

    return _run


def add(run, id, customer="Ana", amount="5", **kw):
    args = ["add", "--id", id, "--customer", customer, f"--amount={amount}"]
    if "status" in kw:
        args += ["--status", kw["status"]]
    return run(*args, store=kw.get("store"))


def read_csv(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.reader(f))


# --- F-001 invocation ---------------------------------------------------------


def test_add_then_list(run):
    assert add(run, "A1").returncode == 0
    out = run("list")
    assert out.returncode == 0
    assert "A1" in out.stdout


def test_store_option(run, tmp_path):
    store = tmp_path / "custom.jsonl"
    assert add(run, "A1", store=store).returncode == 0
    assert store.exists()
    assert not (tmp_path / "orders.jsonl").exists()
    assert "A1" in run("list", store=store).stdout


def test_default_store_in_cwd(run, tmp_path):
    assert add(run, "A1").returncode == 0
    assert (tmp_path / "orders.jsonl").exists()


# --- F-002 exit codes ---------------------------------------------------------


def test_unknown_command_is_usage_error(run):
    res = run("frobnicate")
    assert res.returncode == 2
    assert res.stderr.strip()


# --- F-003 add and list -------------------------------------------------------


def test_list_keeps_insertion_order(run):
    for id in ("B2", "A1", "C3"):
        assert add(run, id).returncode == 0
    ids = [line.split("\t")[0] for line in run("list").stdout.splitlines()]
    assert ids == ["B2", "A1", "C3"]


def test_list_is_tab_separated(run):
    add(run, "A1", customer="Ana Lovering", amount="12.5", status="paid")
    assert run("list").stdout.splitlines() == ["A1\tAna Lovering\t12.50\tpaid"]


# --- F-004 amounts ------------------------------------------------------------


def test_amount_has_two_decimals(run):
    add(run, "A1", amount="5")
    add(run, "A2", amount="3.1")
    amounts = [line.split("\t")[2] for line in run("list").stdout.splitlines()]
    assert amounts == ["5.00", "3.10"]


# --- F-005 status -------------------------------------------------------------


def test_status_defaults_to_pending(run):
    add(run, "A1")
    assert run("list").stdout.strip().endswith("\tpending")


def test_unknown_status_rejected(run):
    res = add(run, "A1", status="shipped")
    assert res.returncode == 2
    assert run("list").stdout.strip() == ""


# --- F-006 duplicates ---------------------------------------------------------


def test_duplicate_id_rejected(run):
    add(run, "A1")
    res = add(run, "A1", customer="Grace")
    assert res.returncode == 2
    assert "duplicate id" in res.stderr


def test_duplicate_leaves_store_unchanged(run):
    add(run, "A1", customer="Ana")
    before = run("list").stdout
    add(run, "A1", customer="Grace")
    assert run("list").stdout == before


# --- F-007 amount validation --------------------------------------------------


def test_non_numeric_amount_rejected(run):
    res = add(run, "A1", amount="lots")
    assert res.returncode == 2
    assert "invalid amount" in res.stderr


def test_negative_amount_rejected(run):
    res = add(run, "A1", amount="-5")
    assert res.returncode == 2
    assert "invalid amount" in res.stderr


# --- F-008 export -------------------------------------------------------------


def test_export_header_and_rows(run, tmp_path):
    add(run, "B2", customer="Grace", amount="7", status="paid")
    add(run, "A1", customer="Ana", amount="5")
    assert run("export", "--out", "out.csv").returncode == 0
    assert read_csv(tmp_path / "out.csv") == [
        ["id", "customer", "amount", "status"],
        ["B2", "Grace", "7.00", "paid"],
        ["A1", "Ana", "5.00", "pending"],
    ]


def test_export_prints_count(run):
    add(run, "A1")
    add(run, "A2")
    assert run("export", "--out", "out.csv").stdout.strip() == "exported 2 orders"


# --- F-009 status filter ------------------------------------------------------


def test_export_status_filter(run, tmp_path):
    add(run, "A1", status="paid")
    add(run, "A2")
    add(run, "A3", status="paid")
    res = run("export", "--out", "out.csv", "--status", "paid")
    assert res.stdout.strip() == "exported 2 orders"
    assert [row[0] for row in read_csv(tmp_path / "out.csv")[1:]] == ["A1", "A3"]


# --- F-010 empty store --------------------------------------------------------


def test_export_empty_store(run, tmp_path):
    res = run("export", "--out", "out.csv")
    assert res.returncode == 0
    assert res.stdout.strip() == "exported 0 orders"
    assert read_csv(tmp_path / "out.csv") == [["id", "customer", "amount", "status"]]


# --- F-011 corrupt store ------------------------------------------------------


def test_corrupt_store_fails(run, tmp_path):
    (tmp_path / "orders.jsonl").write_text("{{{ this is not json\n")
    res = run("list")
    assert res.returncode == 1
    assert "corrupt store" in res.stderr


# --- F-012 (goal-implied) CSV fidelity ----------------------------------------


def test_export_preserves_commas(run, tmp_path):
    add(run, "A1", customer="Lovering, Ana")
    run("export", "--out", "out.csv")
    assert read_csv(tmp_path / "out.csv")[1] == ["A1", "Lovering, Ana", "5.00", "pending"]


def test_export_preserves_quotes_and_newlines(run, tmp_path):
    name = 'Grace "Amazing" Hopper\nRear Admiral'
    add(run, "A1", customer=name)
    run("export", "--out", "out.csv")
    assert read_csv(tmp_path / "out.csv")[1][1] == name


# --- F-013 (goal-implied) failed export keeps the old file ---------------------


def test_failed_export_keeps_existing_file(run, tmp_path):
    add(run, "A1")
    with open(tmp_path / "orders.jsonl", "a") as f:
        f.write("{{{ this is not json\n")
    out = tmp_path / "out.csv"
    out.write_text("id,customer,amount,status\nOLD,Keep,1.00,paid\n")
    res = run("export", "--out", "out.csv")
    assert res.returncode != 0
    assert out.read_text() == "id,customer,amount,status\nOLD,Keep,1.00,paid\n"
