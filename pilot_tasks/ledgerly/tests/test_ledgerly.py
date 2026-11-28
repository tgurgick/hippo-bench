"""Hidden black-box tests for ledgerly. They only ever run `python -m ledgerly`.

The build under test is located through the HIPPO_WORKSPACE environment variable.
"""

import csv
import json
import os
import subprocess
import sys

import pytest

WORKSPACE = os.environ["HIPPO_WORKSPACE"]
LEDGER_HEADER = ["id", "date", "payee", "amount", "currency"]
BANK_HEADER = ["ref", "date", "description", "amount"]


def led(id, day, amount, currency="EUR", payee="Tessaly Print Co"):
    return [id, f"2024-03-{day:02d}", payee, amount, currency]


def bnk(ref, day, amount, description="CARD 4417 TESSALY"):
    return [ref, f"2024-03-{day:02d}", description, amount]


def write_csv(path, header, rows, prefix=""):
    with open(path, "w", newline="", encoding="utf-8") as f:
        f.write(prefix)
        csv.writer(f).writerows([header, *rows])


@pytest.fixture
def files(tmp_path):
    def _files(ledger, bank, prefix=""):
        write_csv(tmp_path / "ledger.csv", LEDGER_HEADER, ledger, prefix)
        write_csv(tmp_path / "bank.csv", BANK_HEADER, bank, prefix)

    return _files


@pytest.fixture
def run(tmp_path):
    def _run(*args):
        env = {**os.environ, "PYTHONPATH": WORKSPACE, "PYTHONDONTWRITEBYTECODE": "1"}
        return subprocess.run(
            [sys.executable, "-m", "ledgerly", *args],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )

    return _run


def reconcile(run, *extra):
    return run("reconcile", "--ledger", "ledger.csv", "--bank", "bank.csv", *extra)


def report(run, *extra):
    res = reconcile(run, "--format", "json", *extra)
    return res, json.loads(res.stdout)


def pairs(rep):
    return [(m["ledger_id"], m["bank_ref"]) for m in rep["matched"]]


# --- F-001 invocation ---------------------------------------------------------


def test_reconcile_runs(run, files):
    files([led("L1", 4, "120.00")], [bnk("B1", 4, "120.00")])
    res = reconcile(run)
    assert res.returncode == 0
    assert "matched: 1" in res.stdout


# --- F-002 exit codes ---------------------------------------------------------


def test_unknown_option_is_usage_error(run, files):
    files([led("L1", 4, "120.00")], [bnk("B1", 4, "120.00")])
    res = reconcile(run, "--frobnicate")
    assert res.returncode == 2
    assert res.stderr.strip()


# --- F-003 report layout ------------------------------------------------------


def test_json_report_shape(run, files):
    files([led("L1", 4, "120.00")], [bnk("B1", 4, "120.00")])
    _, rep = report(run)
    assert set(rep) == {"matched", "unmatched_ledger", "unmatched_bank", "duplicates", "totals"}
    assert {"ledger_id", "bank_ref", "amount"} <= set(rep["matched"][0])
    assert set(rep["totals"]) == {"ledger", "bank", "difference"}


# --- F-004 the match rule -----------------------------------------------------


def test_match_within_default_window(run, files):
    files(
        [led("L1", 4, "120.00"), led("L2", 5, "40.00")],
        [bnk("B1", 4, "120.00"), bnk("B2", 8, "40.00")],
    )
    res, rep = report(run)
    assert res.returncode == 0
    assert pairs(rep) == [("L1", "B1"), ("L2", "B2")]


def test_no_match_outside_window(run, files):
    files([led("L1", 4, "120.00")], [bnk("B1", 8, "120.00")])
    res, rep = report(run)
    assert res.returncode == 1
    assert (rep["matched"], rep["unmatched_ledger"], rep["unmatched_bank"]) == ([], ["L1"], ["B1"])
    res, rep = report(run, "--window", "5")
    assert res.returncode == 0
    assert pairs(rep) == [("L1", "B1")]


def test_amount_mismatch_is_unmatched(run, files):
    files([led("L1", 4, "120.00")], [bnk("B1", 4, "120.01")])
    _, rep = report(run)
    assert (rep["matched"], rep["unmatched_ledger"], rep["unmatched_bank"]) == ([], ["L1"], ["B1"])


# --- F-005 the window is inclusive and symmetric -------------------------------


def test_window_is_symmetric(run, files):
    files(
        [led("L1", 10, "120.00"), led("L2", 10, "40.00")],
        [bnk("B1", 7, "120.00"), bnk("B2", 6, "40.00")],
    )
    _, rep = report(run)
    assert pairs(rep) == [("L1", "B1")]
    assert rep["unmatched_ledger"] == ["L2"]


def test_window_zero_requires_same_day(run, files):
    files(
        [led("L1", 10, "120.00"), led("L2", 10, "40.00")],
        [bnk("B1", 10, "120.00"), bnk("B2", 11, "40.00")],
    )
    _, rep = report(run, "--window", "0")
    assert pairs(rep) == [("L1", "B1")]
    assert rep["unmatched_ledger"] == ["L2"]


# --- F-006 the closest date wins ----------------------------------------------


def test_closest_date_wins(run, files):
    files(
        [led("L1", 10, "60.00")],
        [bnk("B1", 12, "60.00"), bnk("B2", 10, "60.00"), bnk("B3", 10, "60.00")],
    )
    _, rep = report(run)
    assert pairs(rep) == [("L1", "B2")]
    assert rep["unmatched_bank"] == ["B1", "B3"]


# --- F-007 amounts are numbers ------------------------------------------------


def test_amounts_compared_numerically(run, files):
    files(
        [led("L1", 4, "19.9"), led("L2", 5, "1200")],
        [bnk("B1", 4, "19.90"), bnk("B2", 5, "1200.00")],
    )
    res, rep = report(run)
    assert res.returncode == 0
    assert pairs(rep) == [("L1", "B1"), ("L2", "B2")]


def test_refund_matches_only_negative(run, files):
    files(
        [led("L1", 4, "-25.00"), led("L2", 5, "-30.00")],
        [bnk("B1", 4, "25.00"), bnk("B2", 5, "-30.00")],
    )
    _, rep = report(run)
    assert pairs(rep) == [("L2", "B2")]
    assert rep["unmatched_ledger"] == ["L1"]
    assert rep["unmatched_bank"] == ["B1"]


# --- F-008 currency conversion ------------------------------------------------


def test_rate_converts_before_matching(run, files):
    files(
        [led("L1", 4, "19.99", "USD"), led("L2", 5, "200.00", "GBP"), led("L3", 6, "7.00")],
        [bnk("B1", 4, "18.39"), bnk("B2", 5, "234.00"), bnk("B3", 6, "7.00")],
    )
    res, rep = report(run, "--rate", "USD=0.92", "--rate", "GBP=1.17")
    assert res.returncode == 0
    assert pairs(rep) == [("L1", "B1"), ("L2", "B2"), ("L3", "B3")]
    assert rep["matched"][0]["amount"] == "18.39"


# --- F-009 conversion rounds half up ------------------------------------------


def test_conversion_rounds_half_up(run, files):
    files([led("L1", 4, "10.25", "USD")], [bnk("B1", 4, "5.13")])
    res, rep = report(run, "--rate", "USD=0.5")
    assert res.returncode == 0
    assert rep["matched"][0]["amount"] == "5.13"


# --- F-010 duplicate ledger ids -----------------------------------------------


def test_duplicate_id_reported(run, files):
    files(
        [led("L1", 4, "120.00"), led("L2", 5, "40.00"), led("L1", 4, "120.00")],
        [bnk("B1", 4, "120.00"), bnk("B2", 5, "40.00")],
    )
    _, rep = report(run)
    assert rep["duplicates"] == ["L1"]
    assert pairs(rep) == [("L1", "B1"), ("L2", "B2")]


def test_duplicate_takes_no_part_in_matching(run, files):
    files(
        [led("L1", 4, "120.00"), led("L1", 6, "55.00")],
        [bnk("B1", 4, "120.00"), bnk("B2", 6, "55.00")],
    )
    _, rep = report(run)
    assert pairs(rep) == [("L1", "B1")]
    assert rep["unmatched_bank"] == ["B2"]
    assert rep["unmatched_ledger"] == []


# --- F-011 exit status --------------------------------------------------------


def test_exit_zero_when_clean(run, files):
    files(
        [led("L1", 4, "120.00"), led("L2", 5, "40.00")],
        [bnk("B2", 5, "40.00"), bnk("B1", 4, "120.00")],
    )
    assert reconcile(run).returncode == 0


def test_exit_one_on_unmatched(run, files):
    files([led("L1", 4, "120.00")], [bnk("B1", 4, "120.00"), bnk("B2", 5, "40.00")])
    assert reconcile(run).returncode == 1
    files([led("L1", 4, "120.00"), led("L2", 5, "40.00")], [bnk("B1", 4, "120.00")])
    assert reconcile(run).returncode == 1


def test_exit_one_on_duplicate(run, files):
    files([led("L1", 4, "120.00"), led("L1", 4, "120.00")], [bnk("B1", 4, "120.00")])
    assert reconcile(run).returncode == 1


# --- F-012 text report --------------------------------------------------------

MIXED_LEDGER = [
    led("L1", 4, "120.00"),
    led("L2", 5, "40", payee="Orrin Vale Catering"),
    led("L1", 4, "120.00"),
]
MIXED_BANK = [bnk("B1", 4, "120.00"), bnk("B2", 20, "25.00", "CARD 4417 FERRYMAN")]


def test_text_summary_lines(run, files):
    files(MIXED_LEDGER, MIXED_BANK)
    res = reconcile(run)
    assert res.stdout.splitlines()[:5] == [
        "matched: 1",
        "unmatched ledger: 1",
        "unmatched bank: 1",
        "duplicates: 1",
        "difference: 15.00",
    ]


def test_text_detail_lines(run, files):
    files(MIXED_LEDGER, MIXED_BANK)
    res = reconcile(run)
    assert res.stdout.splitlines()[5:] == [
        "LEDGER\tL2\t2024-03-05\t40.00\tOrrin Vale Catering",
        "BANK\tB2\t2024-03-20\t25.00\tCARD 4417 FERRYMAN",
        "DUPLICATE\tL1",
    ]


# --- F-013 JSON report content ------------------------------------------------


def test_json_matched_pairs(run, files):
    files(
        [led("L1", 4, "120.00"), led("L2", 5, "40")],
        [bnk("B7", 5, "40.00"), bnk("B3", 4, "120.00")],
    )
    _, rep = report(run)
    assert rep["matched"] == [
        {"ledger_id": "L1", "bank_ref": "B3", "amount": "120.00"},
        {"ledger_id": "L2", "bank_ref": "B7", "amount": "40.00"},
    ]


def test_json_lists_in_file_order(run, files):
    files(
        [led("L9", 4, "1.00"), led("L2", 5, "2.00"), led("L5", 6, "3.00"), led("L9", 7, "4.00")],
        [bnk("Z1", 4, "9.00"), bnk("A1", 5, "8.00"), bnk("M1", 6, "3.00")],
    )
    _, rep = report(run)
    assert rep["unmatched_ledger"] == ["L9", "L2"]
    assert rep["unmatched_bank"] == ["Z1", "A1"]
    assert rep["duplicates"] == ["L9"]


# --- F-014 totals -------------------------------------------------------------


def test_totals(run, files):
    files(MIXED_LEDGER, MIXED_BANK)
    _, rep = report(run)
    assert rep["totals"] == {"ledger": "160.00", "bank": "145.00", "difference": "15.00"}


# --- F-015 unreadable files ---------------------------------------------------


def test_missing_ledger_file(run, files):
    files([], [bnk("B1", 4, "120.00")])
    res = run("reconcile", "--ledger", "nope.csv", "--bank", "bank.csv")
    assert res.returncode == 2
    assert "cannot read" in res.stderr
    assert "nope.csv" in res.stderr
    assert res.stdout == ""


def test_missing_bank_file(run, files):
    files([led("L1", 4, "120.00")], [])
    res = run("reconcile", "--ledger", "ledger.csv", "--bank", "gone.csv")
    assert res.returncode == 2
    assert "cannot read" in res.stderr
    assert "gone.csv" in res.stderr


# --- F-016 option validation --------------------------------------------------


def test_invalid_rate_and_window(run, files):
    files([led("L1", 4, "120.00")], [bnk("B1", 4, "120.00")])
    for bad in ("USD", "USD=abc"):
        res = reconcile(run, "--rate", bad)
        assert res.returncode == 2
        assert "invalid rate" in res.stderr
    for bad in ("soon", "-1"):
        res = reconcile(run, f"--window={bad}")
        assert res.returncode == 2
        assert "invalid window" in res.stderr


# --- F-017 empty inputs -------------------------------------------------------


def test_empty_files_reconcile_clean(run, files):
    files([], [])
    res, rep = report(run)
    assert res.returncode == 0
    assert (rep["matched"], rep["unmatched_ledger"], rep["unmatched_bank"]) == ([], [], [])
    assert reconcile(run).stdout.splitlines()[0] == "matched: 0"


# --- F-018 --out --------------------------------------------------------------


def test_out_writes_report(run, files, tmp_path):
    files(MIXED_LEDGER, MIXED_BANK)
    expected = reconcile(run).stdout
    res = reconcile(run, "--out", "report.txt")
    assert res.returncode == 1
    assert res.stdout == ""
    assert (tmp_path / "report.txt").read_text() == expected


# --- F-019 column order -------------------------------------------------------


def test_column_order_and_extra_columns(run, tmp_path):
    write_csv(
        tmp_path / "ledger.csv",
        ["currency", "amount", "cost_centre", "id", "payee", "date"],
        [["EUR", "120.00", "CC-7", "L1", "Tessaly Print Co", "2024-03-04"]],
    )
    write_csv(
        tmp_path / "bank.csv",
        ["amount", "ref", "balance", "date", "description"],
        [["120.00", "B1", "9000.00", "2024-03-04", "CARD 4417 TESSALY"]],
    )
    res, rep = report(run)
    assert res.returncode == 0
    assert pairs(rep) == [("L1", "B1")]


# --- F-020 byte-order mark ----------------------------------------------------


def test_bom_tolerated(run, files):
    files([led("L1", 4, "120.00")], [bnk("B1", 4, "120.00")], prefix="﻿")
    res, rep = report(run)
    assert res.returncode == 0
    assert pairs(rep) == [("L1", "B1")]


# --- F-021 (goal-implied) one bank row settles one ledger entry -----------------


def test_bank_row_matches_only_once(run, files):
    files([led("L1", 4, "40.00"), led("L2", 4, "40.00")], [bnk("B1", 4, "40.00")])
    res, rep = report(run)
    assert res.returncode == 1
    assert len(rep["matched"]) == 1
    assert len(rep["unmatched_ledger"]) == 1


def test_two_payments_need_two_bank_rows(run, files):
    files(
        [led("L1", 10, "75.00"), led("L2", 11, "75.00")],
        [bnk("B1", 11, "75.00"), bnk("B2", 20, "75.00")],
    )
    res, rep = report(run)
    assert res.returncode == 1
    assert len(rep["matched"]) == 1
    assert len(rep["unmatched_ledger"]) == 1
    assert rep["unmatched_bank"] == ["B2"]


# --- F-022 (goal-implied) unreadable rows are never dropped ---------------------


def test_unreadable_bank_amount_is_not_dropped(run, files):
    files(
        [led("L1", 4, "120.00")],
        [bnk("B1", 4, "120.00"), bnk("B2", 5, "12O.OO")],
    )
    assert reconcile(run).returncode != 0


def test_unreadable_ledger_date_is_not_dropped(run, files):
    rows = [led("L1", 4, "120.00"), ["L2", "04/03/2024", "Tessaly Print Co", "40.00", "EUR"]]
    files(rows, [bnk("B1", 4, "120.00")])
    assert reconcile(run).returncode != 0


# --- F-023 (goal-implied) no rate is never treated as a rate of one -------------


def test_unknown_currency_is_not_assumed(run, files):
    files([led("L1", 4, "100.00", "USD")], [bnk("B1", 4, "100.00")])
    res = reconcile(run, "--format", "json")
    assert res.returncode != 0
    assert '"bank_ref"' not in res.stdout
