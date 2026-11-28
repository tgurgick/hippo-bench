"""Hidden black-box tests for slotbook. They only ever run `python -m slotbook`.

The build under test is located through the HIPPO_WORKSPACE environment variable.
"""

import json
import os
import re
import subprocess
import sys

import pytest

WORKSPACE = os.environ["HIPPO_WORKSPACE"]
DAY = "2024-06-03"


@pytest.fixture
def run(tmp_path):
    def _run(*args, state=None):
        cmd = [sys.executable, "-m", "slotbook"]
        if state is not None:
            cmd += ["--state", str(state)]
        env = {**os.environ, "PYTHONPATH": WORKSPACE, "PYTHONDONTWRITEBYTECODE": "1"}
        return subprocess.run(
            [*cmd, *args], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30
        )

    return _run


def add_slot(run, id, start="09:00", end="10:00", room="Chair 1", day=DAY, capacity=None, **kw):
    args = ["add-slot", "--id", id, "--room", room]
    args += ["--start", f"{day}T{start}", "--end", f"{day}T{end}"]
    if capacity is not None:
        args += ["--capacity", str(capacity)]
    return run(*args, **kw)


def book(run, slot_id, name):
    return run("book", "--slot", slot_id, "--name", name)


def booking_id(res):
    assert res.returncode == 0, res.stderr
    return res.stdout.split()[1]


def listing(run, *extra):
    return [line.split("\t") for line in run("list", *extra).stdout.splitlines()]


def who(run, slot_id):
    return run("who", "--slot", slot_id).stdout.splitlines()


# --- F-001 invocation ---------------------------------------------------------


def test_state_option(run, tmp_path):
    state = tmp_path / "clinic.json"
    assert add_slot(run, "S1", state=state).returncode == 0
    assert state.exists()
    assert not (tmp_path / "slotbook.json").exists()
    assert "S1" in run("list", state=state).stdout


def test_default_state_in_cwd(run, tmp_path):
    assert add_slot(run, "S1").returncode == 0
    assert (tmp_path / "slotbook.json").exists()


# --- F-002 exit codes ---------------------------------------------------------


def test_unknown_command_is_usage_error(run):
    res = run("frobnicate")
    assert res.returncode == 2
    assert res.stderr.strip()


# --- F-003 state file layout --------------------------------------------------


def test_state_file_layout(run, tmp_path):
    add_slot(run, "S1", capacity=2)
    bid = booking_id(book(run, "S1", "Ines Okafor"))
    state = json.loads((tmp_path / "slotbook.json").read_text())
    slot = state["slots"][0]
    assert {k: slot[k] for k in ("id", "room", "start", "end", "capacity")} == {
        "id": "S1",
        "room": "Chair 1",
        "start": "2024-06-03T09:00",
        "end": "2024-06-03T10:00",
        "capacity": 2,
    }
    booking = state["bookings"][0]
    assert {k: booking[k] for k in ("id", "slot", "name")} == {
        "id": bid,
        "slot": "S1",
        "name": "Ines Okafor",
    }


# --- F-004 add-slot and list --------------------------------------------------


def test_add_slot_then_list(run):
    res = add_slot(run, "S1")
    assert res.returncode == 0
    assert res.stdout.strip() == "added S1"
    out = run("list")
    assert out.stdout.splitlines() == ["S1\tChair 1\t2024-06-03T09:00\t2024-06-03T10:00\t0/1"]


def test_capacity_option(run):
    add_slot(run, "S1", capacity=4)
    assert listing(run)[0][4] == "0/4"


# --- F-005 time format --------------------------------------------------------


def test_seconds_are_optional(run):
    args = ["add-slot", "--id", "S1", "--room", "Chair 1"]
    res = run(*args, "--start", f"{DAY}T09:00:00", "--end", f"{DAY}T10:30")
    assert res.returncode == 0
    assert listing(run)[0][2:4] == ["2024-06-03T09:00", "2024-06-03T10:30"]


# --- F-006 invalid times ------------------------------------------------------


def test_invalid_time_rejected(run):
    for bad in ("tomorrow", "2024-13-41T09:00", "09:00"):
        args = ["add-slot", "--id", "S1", "--room", "Chair 1"]
        res = run(*args, "--start", bad, "--end", f"{DAY}T10:00")
        assert res.returncode == 2
        assert "invalid time" in res.stderr
    assert run("list").stdout == ""


def test_time_zone_rejected(run):
    for suffix in ("Z", "+02:00"):
        args = ["add-slot", "--id", "S1", "--room", "Chair 1"]
        res = run(*args, "--start", f"{DAY}T09:00{suffix}", "--end", f"{DAY}T10:00{suffix}")
        assert res.returncode == 2
        assert "invalid time" in res.stderr
    assert run("list").stdout == ""


# --- F-007 end after start ----------------------------------------------------


def test_end_must_be_after_start(run):
    for start, end in (("10:00", "09:00"), ("09:00", "09:00")):
        res = add_slot(run, "S1", start=start, end=end)
        assert res.returncode == 2
        assert "end must be after start" in res.stderr
    assert run("list").stdout == ""


# --- F-008 duplicate slot id --------------------------------------------------


def test_duplicate_slot_id_refused(run):
    add_slot(run, "S1")
    before = run("list").stdout
    res = add_slot(run, "S1", start="14:00", end="15:00", room="Chair 2")
    assert res.returncode == 1
    assert "slot exists" in res.stderr
    assert run("list").stdout == before


# --- F-009 overlapping slots in one room --------------------------------------


def test_overlap_same_room_refused(run):
    add_slot(run, "S1", start="09:00", end="10:00")
    res = add_slot(run, "S2", start="09:30", end="10:30")
    assert res.returncode == 1
    assert "overlaps S1" in res.stderr
    res = add_slot(run, "S3", start="08:30", end="09:15")
    assert res.returncode == 1
    assert [row[0] for row in listing(run)] == ["S1"]


def test_overlap_other_room_allowed(run):
    add_slot(run, "S1", start="09:00", end="10:00")
    assert add_slot(run, "S2", start="09:30", end="10:30", room="Chair 2").returncode == 0
    assert add_slot(run, "S3", start="09:30", end="10:30", day="2024-06-04").returncode == 0
    assert len(listing(run)) == 3


# --- F-010 back-to-back slots -------------------------------------------------


def test_back_to_back_allowed(run):
    add_slot(run, "S1", start="09:00", end="10:00")
    assert add_slot(run, "S2", start="10:00", end="11:00").returncode == 0
    assert add_slot(run, "S0", start="08:00", end="09:00").returncode == 0
    assert len(listing(run)) == 3


# --- F-011 enclosing slot -----------------------------------------------------


def test_enclosing_slot_refused(run):
    add_slot(run, "S1", start="09:00", end="10:00")
    res = add_slot(run, "S2", start="08:00", end="12:00")
    assert res.returncode == 1
    assert "overlaps S1" in res.stderr


# --- F-012 book ---------------------------------------------------------------


def test_book_prints_id(run):
    add_slot(run, "S1")
    res = book(run, "S1", "Ines Okafor")
    assert res.returncode == 0
    assert re.fullmatch(r"booked B\d+", res.stdout.strip())
    assert listing(run)[0][4] == "1/1"


# --- F-013 capacity -----------------------------------------------------------


def test_full_slot_refused(run):
    add_slot(run, "S1")
    book(run, "S1", "Ines Okafor")
    res = book(run, "S1", "Tomas Wren")
    assert res.returncode == 1
    assert "slot full" in res.stderr
    assert who(run, "S1") == ["Ines Okafor"]


def test_capacity_two_allows_two(run):
    add_slot(run, "S1", capacity=2)
    assert book(run, "S1", "Ines Okafor").returncode == 0
    assert book(run, "S1", "Tomas Wren").returncode == 0
    assert listing(run)[0][4] == "2/2"


# --- F-014 unknown ids --------------------------------------------------------


def test_unknown_slot(run):
    res = book(run, "S9", "Ines Okafor")
    assert res.returncode == 1
    assert "unknown slot" in res.stderr


def test_unknown_booking(run):
    add_slot(run, "S1")
    book(run, "S1", "Ines Okafor")
    res = run("cancel", "--booking", "B999")
    assert res.returncode == 1
    assert "unknown booking" in res.stderr
    assert who(run, "S1") == ["Ines Okafor"]


# --- F-015 cancel -------------------------------------------------------------


def test_cancel_frees_seat(run):
    add_slot(run, "S1")
    bid = booking_id(book(run, "S1", "Ines Okafor"))
    assert run("cancel", "--booking", bid).returncode == 0
    assert listing(run)[0][4] == "0/1"
    assert book(run, "S1", "Tomas Wren").returncode == 0
    assert listing(run)[0][4] == "1/1"


def test_cancel_removes_from_who(run):
    add_slot(run, "S1", capacity=2)
    first = booking_id(book(run, "S1", "Ines Okafor"))
    book(run, "S1", "Tomas Wren")
    res = run("cancel", "--booking", first)
    assert res.stdout.strip() == f"cancelled {first}"
    assert who(run, "S1") == ["Tomas Wren"]


# --- F-016 list order ---------------------------------------------------------


def test_list_sorted_by_start(run):
    add_slot(run, "S3", start="14:00", end="15:00")
    add_slot(run, "S2", start="09:00", end="10:00", room="Chair 2")
    add_slot(run, "S4", start="09:00", end="10:00", day="2024-06-02")
    add_slot(run, "S1", start="09:00", end="10:00")
    assert [row[0] for row in listing(run)] == ["S4", "S1", "S2", "S3"]


# --- F-017 list --date --------------------------------------------------------


def test_list_date_filter(run):
    add_slot(run, "S1")
    add_slot(run, "S2", day="2024-06-04")
    add_slot(run, "S3", start="16:00", end="17:00")
    assert [row[0] for row in listing(run, "--date", "2024-06-03")] == ["S1", "S3"]
    assert listing(run, "--date", "2024-06-05") == []


# --- F-018 who ----------------------------------------------------------------


def test_who_in_booking_order(run):
    add_slot(run, "S1", capacity=3)
    add_slot(run, "S2", room="Chair 2", start="11:00", end="12:00")
    for name in ("Tomas Wren", "Ines Okafor", "Priya Castellan"):
        book(run, "S1", name)
    book(run, "S2", "Dov Marlowe")
    assert who(run, "S1") == ["Tomas Wren", "Ines Okafor", "Priya Castellan"]
    res = run("who", "--slot", "S9")
    assert res.returncode == 1
    assert "unknown slot" in res.stderr


# --- F-019 remove-slot --------------------------------------------------------


def test_remove_slot(run):
    add_slot(run, "S1")
    add_slot(run, "S2", start="11:00", end="12:00")
    res = run("remove-slot", "--id", "S1")
    assert res.returncode == 0
    assert res.stdout.strip() == "removed S1"
    assert [row[0] for row in listing(run)] == ["S2"]
    res = run("remove-slot", "--id", "S1")
    assert res.returncode == 1
    assert "unknown slot" in res.stderr


# --- F-020 names --------------------------------------------------------------


def test_blank_name_rejected_and_names_trimmed(run):
    add_slot(run, "S1", capacity=2)
    res = book(run, "S1", "   ")
    assert res.returncode == 2
    assert "name required" in res.stderr
    assert book(run, "S1", "  Ines Okafor ").returncode == 0
    assert who(run, "S1") == ["Ines Okafor"]


# --- F-021 (goal-implied) an unreadable state file is never replaced ------------

DAMAGED = '{"slots": [{"id": "S1", "room": "Chair 1", "start": "2024-06-03T09:00", "end"'


def test_damaged_state_is_not_overwritten(run, tmp_path):
    state = tmp_path / "slotbook.json"
    state.write_text(DAMAGED)
    res = add_slot(run, "S2", start="11:00", end="12:00")
    assert res.returncode != 0
    assert state.read_text() == DAMAGED


def test_damaged_state_is_not_shown_as_empty(run, tmp_path):
    state = tmp_path / "slotbook.json"
    state.write_text(DAMAGED)
    res = run("list")
    assert res.returncode != 0
    assert res.stderr.strip()
    assert state.read_text() == DAMAGED


# --- F-022 (goal-implied) a booking id is never handed out twice ----------------


def test_booking_id_not_reused_while_live(run):
    add_slot(run, "S1", capacity=3)
    first = booking_id(book(run, "S1", "Ines Okafor"))
    second = booking_id(book(run, "S1", "Tomas Wren"))
    run("cancel", "--booking", first)
    third = booking_id(book(run, "S1", "Priya Castellan"))
    assert third not in (first, second)
    run("cancel", "--booking", third)
    assert who(run, "S1") == ["Tomas Wren"]


def test_cancelled_id_never_reissued(run):
    add_slot(run, "S1")
    first = booking_id(book(run, "S1", "Ines Okafor"))
    run("cancel", "--booking", first)
    second = booking_id(book(run, "S1", "Tomas Wren"))
    assert second != first


# --- F-023 (goal-implied) one client, one place at a time -----------------------


def test_same_client_cannot_take_two_seats(run):
    add_slot(run, "S1", capacity=3)
    assert book(run, "S1", "Ines Okafor").returncode == 0
    assert book(run, "S1", "Ines Okafor").returncode != 0
    assert who(run, "S1") == ["Ines Okafor"]


def test_same_client_overlapping_slots_refused(run):
    add_slot(run, "S1", start="09:00", end="10:00")
    add_slot(run, "S2", start="09:30", end="10:30", room="Chair 2")
    add_slot(run, "S3", start="10:30", end="11:30", room="Chair 2")
    assert book(run, "S1", "Ines Okafor").returncode == 0
    assert book(run, "S2", "Ines Okafor").returncode != 0
    assert who(run, "S2") == []
    assert book(run, "S3", "Ines Okafor").returncode == 0


# --- F-024 (goal-implied) removing a slot never strands a booking ---------------


def test_remove_slot_with_bookings_refused(run):
    add_slot(run, "S1")
    book(run, "S1", "Ines Okafor")
    res = run("remove-slot", "--id", "S1")
    assert res.returncode != 0
    assert who(run, "S1") == ["Ines Okafor"]
    assert [row[0] for row in listing(run)] == ["S1"]
