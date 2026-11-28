"""Hidden black-box tests for ledgerly change request cr1 (tolerance, delta, exit code)."""

import csv
import json
import os
import subprocess
import sys

import pytest

WORKSPACE = os.environ["HIPPO_WORKSPACE"]


def led(id, day, amount):
    return [id, f"2024-03-{day:02d}", "Tessaly Print Co", amount, "EUR"]


def bnk(ref, day, amount):
    return [ref, f"2024-03-{day:02d}", "CARD 4417 TESSALY", amount]


@pytest.fixture
def report(tmp_path):
    def _report(ledger, bank, *extra):
        tables = (
            ("ledger.csv", ["id", "date", "payee", "amount", "currency"], ledger),
            ("bank.csv", ["ref", "date", "description", "amount"], bank),
        )
        for name, header, rows in tables:
            with open(tmp_path / name, "w", newline="", encoding="utf-8") as f:
                csv.writer(f).writerows([header, *rows])
        env = {**os.environ, "PYTHONPATH": WORKSPACE, "PYTHONDONTWRITEBYTECODE": "1"}
        cmd = [sys.executable, "-m", "ledgerly", "reconcile", "--ledger", "ledger.csv"]
        res = subprocess.run(
            [*cmd, "--bank", "bank.csv", "--format", "json", *extra],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        return res, (json.loads(res.stdout) if res.stdout.strip() else None)

    return _report


def pairs(rep):
    return [(m["ledger_id"], m["bank_ref"]) for m in rep["matched"]]


def test_tolerance_matches_small_difference(report):
    ledger = [led("L1", 4, "50.00"), led("L2", 5, "80.00")]
    bank = [bnk("B1", 4, "50.01"), bnk("B2", 5, "79.99")]
    res, rep = report(ledger, bank, "--tolerance", "0.01")
    assert res.returncode == 0
    assert pairs(rep) == [("L1", "B1"), ("L2", "B2")]


def test_tolerance_is_inclusive(report):
    ledger = [led("L1", 4, "50.00"), led("L2", 5, "80.00")]
    bank = [bnk("B1", 4, "50.05"), bnk("B2", 5, "80.06")]
    res, rep = report(ledger, bank, "--tolerance", "0.05")
    assert res.returncode == 1
    assert pairs(rep) == [("L1", "B1")]
    assert rep["unmatched_ledger"] == ["L2"]


def test_default_tolerance_is_exact(report):
    res, rep = report([led("L1", 4, "50.00")], [bnk("B1", 4, "50.01")])
    assert res.returncode == 1
    assert rep["matched"] == []


def test_smallest_difference_then_closest_date(report):
    ledger = [led("L1", 10, "50.00"), led("L2", 10, "90.00")]
    bank = [
        bnk("B1", 10, "50.01"),
        bnk("B2", 12, "50.00"),
        bnk("B3", 12, "90.01"),
        bnk("B4", 10, "90.01"),
    ]
    _, rep = report(ledger, bank, "--tolerance", "0.02")
    assert pairs(rep) == [("L1", "B2"), ("L2", "B4")]
    assert rep["unmatched_bank"] == ["B1", "B3"]


def test_invalid_tolerance(report):
    for bad in ("--tolerance=-0.01", "--tolerance=lots"):
        res, _ = report([led("L1", 4, "50.00")], [bnk("B1", 4, "50.00")], bad)
        assert res.returncode == 2
        assert "invalid tolerance" in res.stderr


def test_matched_pairs_carry_delta(report):
    ledger = [led("L1", 4, "50.00"), led("L2", 5, "80"), led("L3", 6, "7.00")]
    bank = [bnk("B3", 6, "7.00"), bnk("B2", 5, "80.02"), bnk("B1", 4, "49.99")]
    _, rep = report(ledger, bank, "--tolerance", "0.02")
    assert rep["matched"] == [
        {"ledger_id": "L1", "bank_ref": "B1", "amount": "50.00", "delta": "-0.01"},
        {"ledger_id": "L2", "bank_ref": "B2", "amount": "80.00", "delta": "0.02"},
        {"ledger_id": "L3", "bank_ref": "B3", "amount": "7.00", "delta": "0.00"},
    ]


def test_duplicates_alone_exit_zero(report):
    ledger = [led("L1", 4, "50.00"), led("L1", 4, "50.00")]
    res, rep = report(ledger, [bnk("B1", 4, "50.00")])
    assert res.returncode == 0
    assert rep["duplicates"] == ["L1"]
