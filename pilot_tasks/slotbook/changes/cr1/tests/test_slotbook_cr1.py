"""Hidden black-box tests for slotbook change request cr1 (the waitlist)."""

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
            [sys.executable, "-m", "slotbook", *args],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )

    return _run


@pytest.fixture
def full_slot(run):
    """S1 with one place, taken by Ines Okafor. Returns her booking id."""
    args = ["add-slot", "--id", "S1", "--room", "Chair 1"]
    assert run(*args, "--start", "2024-06-03T09:00", "--end", "2024-06-03T10:00").returncode == 0
    return book(run, "Ines Okafor").stdout.split()[1]


def book(run, name):
    res = run("book", "--slot", "S1", "--name", name)
    assert res.returncode == 0, res.stderr
    return res


def who(run):
    return run("who", "--slot", "S1").stdout.splitlines()


def test_full_slot_waitlists(run, full_slot):
    res = book(run, "Tomas Wren")
    verb, booking_id = res.stdout.split()
    assert verb == "waitlisted"
    assert booking_id != full_slot


def test_cancel_promotes_longest_waiting(run, full_slot):
    second = book(run, "Tomas Wren").stdout.split()[1]
    book(run, "Priya Castellan")
    res = run("cancel", "--booking", full_slot)
    assert res.returncode == 0
    assert res.stdout.splitlines() == [f"cancelled {full_slot}", f"promoted {second}"]
    assert who(run) == ["Tomas Wren", "Priya Castellan\twaitlist"]


def test_cancelling_waitlisted_promotes_nobody(run, full_slot):
    second = book(run, "Tomas Wren").stdout.split()[1]
    book(run, "Priya Castellan")
    res = run("cancel", "--booking", second)
    assert res.stdout.splitlines() == [f"cancelled {second}"]
    assert who(run) == ["Ines Okafor", "Priya Castellan\twaitlist"]


def test_who_marks_waitlisted_clients(run, full_slot):
    book(run, "Tomas Wren")
    book(run, "Priya Castellan")
    assert who(run) == ["Ines Okafor", "Tomas Wren\twaitlist", "Priya Castellan\twaitlist"]


def test_list_counts_confirmed_only(run, full_slot):
    book(run, "Tomas Wren")
    assert run("list").stdout.splitlines()[0].split("\t")[4] == "1/1"
    run("cancel", "--booking", full_slot)
    assert run("list").stdout.splitlines()[0].split("\t")[4] == "1/1"


def test_state_records_waitlisted(run, full_slot, tmp_path):
    book(run, "Tomas Wren")
    bookings = json.loads((tmp_path / "slotbook.json").read_text())["bookings"]
    assert [(b["name"], b["waitlisted"]) for b in bookings] == [
        ("Ines Okafor", False),
        ("Tomas Wren", True),
    ]
