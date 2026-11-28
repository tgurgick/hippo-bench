"""Hidden black-box tests for logsift. They only ever run `python -m logsift`.

The build under test is located through the HIPPO_WORKSPACE environment variable.
"""

import json
import os
import subprocess
import sys

import pytest

WORKSPACE = os.environ["HIPPO_WORKSPACE"]


def rec(second, level="info", msg="ok", **extra):
    return {"ts": f"2024-05-01T12:00:{second:02d}", "level": level, "msg": msg, **extra}


@pytest.fixture
def log(tmp_path):
    def _log(records, name="app.log"):
        lines = [r if isinstance(r, str) else json.dumps(r) for r in records]
        (tmp_path / name).write_text("\n".join(lines) + "\n", encoding="utf-8")
        return name

    return _log


@pytest.fixture
def run(tmp_path):
    def _run(*args, stdin=None):
        env = {**os.environ, "PYTHONPATH": WORKSPACE, "PYTHONDONTWRITEBYTECODE": "1"}
        return subprocess.run(
            [sys.executable, "-m", "logsift", *args],
            cwd=tmp_path,
            env=env,
            input=stdin,
            capture_output=True,
            text=True,
            timeout=30,
        )

    return _run


def records(res):
    return [json.loads(line) for line in res.stdout.splitlines()]


def msgs(res):
    return [r["msg"] for r in records(res)]


SERVICES = [
    rec(1, "info", "a", service="billing"),
    rec(2, "error", "b", service="billing"),
    rec(3, "warn", "c", service="search"),
    rec(4, "error", "d", service="search"),
    rec(5, "error", "e", service="billing"),
    rec(6, "debug", "f", service="auth"),
]


# --- F-001 invocation ---------------------------------------------------------


def test_filter_runs(run, log):
    res = run("filter", log([rec(1), rec(2)]))
    assert res.returncode == 0
    assert len(res.stdout.splitlines()) == 2


def test_count_runs(run, log):
    res = run("count", "--by", "level", log([rec(1), rec(2)]))
    assert res.returncode == 0
    assert "info" in res.stdout


# --- F-002 exit codes ---------------------------------------------------------


def test_unknown_command_is_usage_error(run, log):
    res = run("frobnicate", log([rec(1)]))
    assert res.returncode == 2
    assert res.stderr.strip()


# --- F-003 output layout ------------------------------------------------------


def test_count_text_is_tab_separated(run, log):
    res = run("count", "--by", "service", log(SERVICES))
    rows = [line.split("\t") for line in res.stdout.splitlines()]
    assert rows and all(len(row) == 2 and row[1].isdigit() for row in rows)


# --- F-004 filter passes records through --------------------------------------


def test_filter_preserves_fields(run, log):
    original = [
        rec(1, "info", "paid", order={"id": 7, "items": ["a", "b"]}, amount=12.5, ok=True),
        rec(2, "warn", "café fermé", user=None),
    ]
    res = run("filter", log(original))
    assert records(res) == original


def test_filter_keeps_input_order(run, log):
    res = run("filter", log([rec(30, msg="late"), rec(10, msg="early"), rec(20, msg="mid")]))
    assert msgs(res) == ["late", "early", "mid"]


# --- F-005 level threshold ----------------------------------------------------


def test_level_threshold(run, log):
    res = run("filter", "--level", "warn", log(SERVICES))
    assert msgs(res) == ["b", "c", "d", "e"]


def test_level_error_and_debug(run, log):
    name = log(SERVICES)
    assert msgs(run("filter", "--level", "error", name)) == ["b", "d", "e"]
    assert msgs(run("filter", "--level", "debug", name)) == ["a", "b", "c", "d", "e", "f"]


# --- F-006 time range ---------------------------------------------------------


def test_since(run, log):
    res = run("filter", "--since", "2024-05-01T12:00:04", log(SERVICES))
    assert msgs(res) == ["d", "e", "f"]


def test_until(run, log):
    name = log([rec(10, msg="a"), rec(30, msg="c"), rec(20, msg="b")])
    res = run("filter", "--until", "2024-05-01T12:00:25", name)
    assert msgs(res) == ["a", "b"]


def test_range_is_inclusive(run, log):
    res = run(
        "filter",
        "--since",
        "2024-05-01T12:00:02",
        "--until",
        "2024-05-01T12:00:04",
        log(SERVICES),
    )
    assert msgs(res) == ["b", "c", "d"]


# --- F-007 times are times, not text ------------------------------------------


def test_fractional_seconds_compare_as_times(run, log):
    name = log(
        [
            {"ts": "2024-05-01T12:00:01.900", "level": "info", "msg": "before"},
            {"ts": "2024-05-01T12:00:02", "level": "info", "msg": "on"},
            {"ts": "2024-05-01T12:00:02.250", "level": "info", "msg": "after"},
        ]
    )
    res = run("filter", "--since", "2024-05-01T12:00:02.000", name)
    assert msgs(res) == ["on", "after"]


def test_date_only_since_means_midnight(run, log):
    name = log(
        [
            {"ts": "2024-05-01T23:59:59", "level": "info", "msg": "yesterday"},
            {"ts": "2024-05-02T00:00:00", "level": "info", "msg": "midnight"},
            {"ts": "2024-05-02T08:15:00.5", "level": "info", "msg": "morning"},
        ]
    )
    res = run("filter", "--since", "2024-05-02", name)
    assert msgs(res) == ["midnight", "morning"]


# --- F-008 --where ------------------------------------------------------------


def test_where_single(run, log):
    res = run("filter", "--where", "service=billing", log(SERVICES))
    assert msgs(res) == ["a", "b", "e"]


def test_where_repeated_is_and(run, log):
    name = log([*SERVICES, rec(7, "error", "g", region="eu")])
    res = run("filter", "--where", "service=billing", "--where", "level=error", name)
    assert msgs(res) == ["b", "e"]
    assert msgs(run("filter", "--where", "region=eu", name)) == ["g"]


# --- F-009 --where on values that are not strings -----------------------------


def test_where_matches_non_strings(run, log):
    name = log(
        [
            rec(1, msg="a", status=500, retry=True),
            rec(2, msg="b", status="500", retry=False),
            rec(3, msg="c", status=200, retry=True),
        ]
    )
    assert msgs(run("filter", "--where", "status=500", name)) == ["a", "b"]
    assert msgs(run("filter", "--where", "retry=true", name)) == ["a", "c"]


# --- F-010 several files ------------------------------------------------------


def test_multiple_files_in_order(run, log):
    late = log([rec(40, msg="late-1"), rec(41, msg="late-2")], "b.log")
    early = log([rec(1, msg="early-1")], "a.log")
    res = run("filter", late, early)
    assert msgs(res) == ["late-1", "late-2", "early-1"]


# --- F-011 count --by ---------------------------------------------------------


def test_count_by_level(run, log):
    res = run("count", "--by", "level", log(SERVICES))
    assert sorted(res.stdout.splitlines()) == ["debug\t1", "error\t3", "info\t1", "warn\t1"]


# --- F-012 count ordering -----------------------------------------------------


def test_count_sorted_by_count_then_value(run, log):
    hosts = ["web-3", "web-1", "web-2", "web-9", "web-3", "web-9", "web-2", "web-1", "web-9"]
    name = log([rec(i, host=h) for i, h in enumerate(hosts)])
    res = run("count", "--by", "host", name)
    assert res.stdout.splitlines() == ["web-9\t3", "web-1\t2", "web-2\t2", "web-3\t2"]


# --- F-013 count honours filters ----------------------------------------------


def test_count_with_filters(run, log):
    filters = ["--level", "warn", "--since", "2024-05-01T12:00:03"]
    res = run("count", "--by", "service", *filters, log(SERVICES))
    assert res.stdout.splitlines() == ["search\t2", "billing\t1"]


# --- F-014 count --format json ------------------------------------------------


def test_count_json(run, log):
    res = run("count", "--by", "level", "--format", "json", log(SERVICES))
    assert json.loads(res.stdout) == {"error": 3, "debug": 1, "info": 1, "warn": 1}


# --- F-015 malformed lines ----------------------------------------------------

TRUNCATED = '{"ts": "2024-05-01T12:00:02", "level": "info", "msg": "trunca'


def test_malformed_line_skipped(run, log):
    res = run("filter", log([rec(1, msg="a"), TRUNCATED, rec(3, msg="c")]))
    assert res.returncode == 0
    assert msgs(res) == ["a", "c"]


def test_malformed_count_reported(run, log):
    first = log([rec(1, msg="a"), TRUNCATED, rec(3, msg="c")], "a.log")
    second = log(["not json at all", rec(4, msg="d")], "b.log")
    res = run("count", "--by", "level", first, second)
    assert res.stdout.splitlines() == ["info\t3"]
    assert "malformed lines skipped: 2" in res.stderr


# --- F-016 --strict -----------------------------------------------------------


def test_strict_fails_on_malformed(run, log):
    res = run("filter", "--strict", log([rec(1), rec(2), TRUNCATED, rec(4)]))
    assert res.returncode == 1
    assert "malformed line" in res.stderr
    assert "app.log:3" in res.stderr
    assert run("filter", "--strict", log([rec(1), rec(2)])).returncode == 0


# --- F-017 blank lines --------------------------------------------------------


def test_blank_lines_are_not_malformed(run, log):
    res = run("filter", log([rec(1, msg="a"), "", "   ", rec(2, msg="b"), ""]))
    assert res.returncode == 0
    assert msgs(res) == ["a", "b"]
    assert res.stderr == ""


# --- F-018 unreadable file ----------------------------------------------------


def test_missing_file(run):
    res = run("filter", "nope.log")
    assert res.returncode == 1
    assert "cannot read" in res.stderr
    assert "nope.log" in res.stderr


# --- F-019 text format --------------------------------------------------------


def test_text_format(run, log):
    name = log([rec(1, "error", "payment declined", service="billing"), rec(2, "info", "ok")])
    res = run("filter", "--format", "text", name)
    assert res.stdout.splitlines() == [
        "2024-05-01T12:00:01 error payment declined",
        "2024-05-01T12:00:02 info ok",
    ]


# --- F-020 option validation --------------------------------------------------


def test_invalid_time_option(run, log):
    name = log([rec(1)])
    for option in ("--since", "--until"):
        res = run("filter", option, "yesterday", name)
        assert res.returncode == 2
        assert "invalid time" in res.stderr


def test_where_needs_equals(run, log):
    res = run("filter", "--where", "service", log([rec(1)]))
    assert res.returncode == 2
    assert "invalid filter" in res.stderr


# --- F-021 stdin --------------------------------------------------------------


def test_dash_reads_stdin(run):
    lines = "\n".join(json.dumps(r) for r in SERVICES) + "\n"
    res = run("filter", "--level", "error", "-", stdin=lines)
    assert res.returncode == 0
    assert msgs(res) == ["b", "d", "e"]


# --- F-022 (goal-implied) levels match whatever their case ----------------------


def test_level_matches_any_case(run, log):
    name = log([rec(1, "ERROR", "a"), rec(2, "Error", "b"), rec(3, "error", "c"), rec(4, "INFO")])
    assert msgs(run("filter", "--level", "error", name)) == ["a", "b", "c"]


def test_level_threshold_any_case(run, log):
    name = log([rec(1, "WARN", "a"), rec(2, "Info", "b"), rec(3, "Error", "c"), rec(4, "DEBUG")])
    assert msgs(run("filter", "--level", "warn", name)) == ["a", "c"]


# --- F-023 (goal-implied) counts add up ----------------------------------------


def test_count_includes_records_without_the_field(run, log):
    name = log([*SERVICES, rec(7, "error", "g"), rec(8, "error", "h")])
    res = run("count", "--by", "service", name)
    assert res.returncode == 0
    totals = [int(line.rsplit("\t", 1)[1]) for line in res.stdout.splitlines()]
    assert sum(totals) == 8
    assert len(totals) == 4


# --- F-024 (goal-implied) one record, one line ----------------------------------


def test_text_output_is_one_line_per_record(run, log):
    trace = "upstream failed\nTraceback (most recent call last):\n  File pay.py, line 9"
    name = log([rec(1, "error", trace), rec(2, "info", "ok")])
    res = run("filter", "--format", "text", name)
    lines = res.stdout.splitlines()
    assert len(lines) == 2
    assert lines[0].startswith("2024-05-01T12:00:01 error upstream failed")
    assert "pay.py" in lines[0]
    assert lines[1] == "2024-05-01T12:00:02 info ok"
