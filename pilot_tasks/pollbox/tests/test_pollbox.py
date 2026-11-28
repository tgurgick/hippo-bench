"""Hidden black-box tests for pollbox. They only ever run `python -m pollbox`.

The build under test is located through the HIPPO_WORKSPACE environment variable.
"""

import csv
import json
import os
import subprocess
import sys

import pytest

WORKSPACE = os.environ["HIPPO_WORKSPACE"]

SURVEY = {
    "title": "Canteen survey",
    "questions": [
        {
            "id": "lunch",
            "type": "single",
            "text": "Do you eat lunch in the canteen?",
            "options": ["yes", "no", "sometimes"],
        },
        {
            "id": "dishes",
            "type": "multi",
            "text": "Which dishes would you like more often?",
            "options": ["soup", "salad", "curry", "pasta"],
            "max_choices": 2,
        },
        {"id": "rating", "type": "scale", "text": "Rate the canteen.", "min": 1, "max": 5},
        {"id": "comment", "type": "text", "text": "Anything else?"},
    ],
}
COLUMNS = ["respondent_id", "submitted_at", "lunch", "dishes", "rating", "comment"]


@pytest.fixture
def run(tmp_path):
    (tmp_path / "survey.json").write_text(json.dumps(SURVEY))

    def _run(*args):
        env = {**os.environ, "PYTHONPATH": WORKSPACE, "PYTHONDONTWRITEBYTECODE": "1"}
        return subprocess.run(
            [sys.executable, "-m", "pollbox", *args],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )

    return _run


def at(minute):
    return f"2031-03-04T09:{minute:02d}:00"


def resp(respondent_id, minute=0, **answers):
    return {"respondent_id": respondent_id, "submitted_at": at(minute), **answers}


def write_csv(path, rows, columns=COLUMNS, encoding="utf-8"):
    with open(path, "w", newline="", encoding=encoding) as f:
        writer = csv.DictWriter(f, fieldnames=columns, restval="", lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def tally(run, *extra, files=("responses.csv",)):
    res = run("tally", "--survey", "survey.json", "--format", "json", *extra, *files)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def report_for(run, tmp_path, rows, *extra, columns=COLUMNS):
    write_csv(tmp_path / "responses.csv", rows, columns)
    return tally(run, *extra)


def question(report, qid):
    return next(q for q in report["questions"] if q["id"] == qid)


def counts(report, qid):
    return {o["option"]: o["count"] for o in question(report, qid)["options"]}


def percents(report, qid):
    return {o["option"]: o["percent"] for o in question(report, qid)["options"]}


THREE = [
    resp("R-01", lunch="yes", dishes="soup;curry", rating="4", comment="More vegetarian food"),
    resp("R-02", lunch="no", dishes="curry", rating="2"),
    resp("R-03", lunch="yes", dishes="salad", rating="5", comment="Longer opening hours"),
]


# --- F-001 invocation ---------------------------------------------------------


def test_text_is_the_default_format(run, tmp_path):
    write_csv(tmp_path / "responses.csv", THREE)
    res = run("tally", "--survey", "survey.json", "responses.csv")
    assert res.returncode == 0
    assert res.stdout.splitlines()[0] == "Canteen survey"


def test_out_writes_report_to_file(run, tmp_path):
    write_csv(tmp_path / "responses.csv", THREE)
    res = run(
        "tally", "--survey", "survey.json", "--format", "json", "--out", "r.json", "responses.csv"
    )
    assert (res.returncode, res.stdout) == (0, "")
    assert json.loads((tmp_path / "r.json").read_text())["responses"]["counted"] == 3


# --- F-002 exit codes ---------------------------------------------------------


def test_unknown_option_is_usage_error(run, tmp_path):
    write_csv(tmp_path / "responses.csv", THREE)
    res = run("tally", "--survey", "survey.json", "--format", "yaml", "responses.csv")
    assert res.returncode == 2
    assert res.stderr.strip()


# --- F-003 survey definition ----------------------------------------------------


def test_all_question_types_accepted(run, tmp_path):
    report = report_for(run, tmp_path, THREE)
    assert report["survey"] == "Canteen survey"
    assert [(q["id"], q["type"]) for q in report["questions"]] == [
        ("lunch", "single"),
        ("dishes", "multi"),
        ("rating", "scale"),
        ("comment", "text"),
    ]


# --- F-004 response file layout ---------------------------------------------------


def test_columns_in_any_order(run, tmp_path):
    shuffled = ["rating", "submitted_at", "comment", "dishes", "respondent_id", "lunch"]
    report = report_for(run, tmp_path, THREE, columns=shuffled)
    assert counts(report, "lunch") == {"yes": 2, "no": 1, "sometimes": 0}
    assert counts(report, "dishes") == {"soup": 1, "salad": 1, "curry": 2, "pasta": 0}


# --- F-005 JSON report layout -----------------------------------------------------


def test_json_report_shape(run, tmp_path):
    report = report_for(run, tmp_path, THREE)
    assert set(report) == {"survey", "weighted", "responses", "questions"}
    assert report["weighted"] is False
    assert report["responses"] == {"read": 3, "counted": 3, "duplicates": 0, "rejected": 0}
    assert question(report, "lunch") == {
        "id": "lunch",
        "type": "single",
        "answered": 3,
        "options": [
            {"option": "yes", "count": 2, "percent": 66.7},
            {"option": "no", "count": 1, "percent": 33.3},
            {"option": "sometimes", "count": 0, "percent": 0.0},
        ],
    }
    assert set(question(report, "rating")) == {"id", "type", "answered", "options", "mean"}
    assert question(report, "comment") == {"id": "comment", "type": "text", "answered": 2}


# --- F-006 text report layout -----------------------------------------------------


def test_text_report_layout(run, tmp_path):
    write_csv(tmp_path / "responses.csv", THREE)
    res = run("tally", "--survey", "survey.json", "--format", "text", "responses.csv")
    assert res.returncode == 0
    assert res.stdout.splitlines() == [
        "Canteen survey",
        "responses: 3 read, 3 counted, 0 duplicates, 0 rejected",
        "",
        "lunch (single) answered: 3",
        "  yes\t2\t66.7%",
        "  no\t1\t33.3%",
        "  sometimes\t0\t0.0%",
        "",
        "dishes (multi) answered: 3",
        "  soup\t1\t33.3%",
        "  salad\t1\t33.3%",
        "  curry\t2\t66.7%",
        "  pasta\t0\t0.0%",
        "",
        "rating (scale) answered: 3",
        "  1\t0\t0.0%",
        "  2\t1\t33.3%",
        "  3\t0\t0.0%",
        "  4\t1\t33.3%",
        "  5\t1\t33.3%",
        "  mean\t3.67",
        "",
        "comment (text) answered: 2",
    ]


# --- F-007 single-choice questions --------------------------------------------------


def test_single_choice_counts(run, tmp_path):
    rows = [resp(f"R-{n:02d}", lunch=a) for n, a in enumerate(["no", "yes", "no", "no"])]
    report = report_for(run, tmp_path, rows)
    # Options come back in the survey's order, including one nobody chose.
    assert [o["option"] for o in question(report, "lunch")["options"]] == ["yes", "no", "sometimes"]
    assert counts(report, "lunch") == {"yes": 1, "no": 3, "sometimes": 0}
    assert percents(report, "lunch") == {"yes": 25.0, "no": 75.0, "sometimes": 0.0}


# --- F-008 multiple-choice questions ------------------------------------------------


def test_multi_choice_counts(run, tmp_path):
    rows = [
        resp("R-01", dishes="soup;pasta"),
        resp("R-02", dishes="pasta"),
        resp("R-03", dishes="curry;soup"),
        resp("R-04", dishes="pasta;curry"),
    ]
    report = report_for(run, tmp_path, rows)
    assert question(report, "dishes")["answered"] == 4
    assert counts(report, "dishes") == {"soup": 2, "salad": 0, "curry": 2, "pasta": 3}
    # Shares are of respondents, so they can add up to more than 100.
    assert percents(report, "dishes") == {"soup": 50.0, "salad": 0.0, "curry": 50.0, "pasta": 75.0}


# --- F-009 scale questions ------------------------------------------------------------


def test_scale_counts_and_mean(run, tmp_path):
    rows = [resp(f"R-{n:02d}", rating=r) for n, r in enumerate(["5", "4", "4", "1", "3", "4", "2"])]
    report = report_for(run, tmp_path, rows)
    assert counts(report, "rating") == {"1": 1, "2": 1, "3": 1, "4": 3, "5": 1}
    assert question(report, "rating")["mean"] == 3.29


# --- F-010 skipped questions ----------------------------------------------------------


def test_blank_answer_is_skipped(run, tmp_path):
    rows = [resp("R-01", lunch="yes"), resp("R-02", rating="3"), resp("R-03")]
    report = report_for(run, tmp_path, rows)
    assert report["responses"] == {"read": 3, "counted": 3, "duplicates": 0, "rejected": 0}
    assert [q["answered"] for q in report["questions"]] == [1, 0, 1, 0]
    assert counts(report, "lunch") == {"yes": 1, "no": 0, "sometimes": 0}


def test_percent_is_share_of_those_who_answered(run, tmp_path):
    rows = [
        resp("R-01", lunch="yes", rating="2"),
        resp("R-02", lunch="no"),
        resp("R-03", rating="4"),
        resp("R-04", rating="4"),
    ]
    report = report_for(run, tmp_path, rows)
    assert percents(report, "lunch") == {"yes": 50.0, "no": 50.0, "sometimes": 0.0}
    assert percents(report, "rating")["4"] == 66.7
    # A question nobody answered has no shares and no mean.
    assert set(percents(report, "dishes").values()) == {0.0}
    assert question(report_for(run, tmp_path, [resp("R-01")]), "rating")["mean"] is None


# --- F-011 rounding ---------------------------------------------------------------------


def test_percent_rounds_half_up(run, tmp_path):
    rows = [resp(f"R-{n:02d}", lunch="yes" if n == 0 else "no") for n in range(16)]
    report = report_for(run, tmp_path, rows)
    # 1 of 16 is 6.25% and 15 of 16 is 93.75%.
    assert percents(report, "lunch") == {"yes": 6.3, "no": 93.8, "sometimes": 0.0}


# --- F-012 answers that are not allowed -----------------------------------------------


def test_unknown_option_rejects_response(run, tmp_path):
    rows = [*THREE, resp("R-04", lunch="maybe")]
    report = report_for(run, tmp_path, rows)
    assert report["responses"] == {"read": 4, "counted": 3, "duplicates": 0, "rejected": 1}
    assert counts(report, "lunch") == {"yes": 2, "no": 1, "sometimes": 0}


@pytest.mark.parametrize("rating", ["6", "0", "3.5", "high"])
def test_scale_out_of_range_rejected(run, tmp_path, rating):
    rows = [*THREE, resp("R-04", rating=rating)]
    report = report_for(run, tmp_path, rows)
    assert report["responses"]["rejected"] == 1
    assert counts(report, "rating") == {"1": 0, "2": 1, "3": 0, "4": 1, "5": 1}


def test_rejected_response_counts_nothing(run, tmp_path):
    rows = [*THREE, resp("R-04", lunch="sometimes", dishes="pasta", rating="9", comment="Hm")]
    report = report_for(run, tmp_path, rows)
    assert report["responses"] == {"read": 4, "counted": 3, "duplicates": 0, "rejected": 1}
    assert counts(report, "lunch")["sometimes"] == 0
    assert counts(report, "dishes")["pasta"] == 0
    assert [q["answered"] for q in report["questions"]] == [3, 3, 3, 2]


# --- F-013 too many choices -----------------------------------------------------------


def test_too_many_choices_rejected(run, tmp_path):
    rows = [resp("R-01", dishes="soup;salad"), resp("R-02", dishes="soup;salad;curry")]
    report = report_for(run, tmp_path, rows)
    assert report["responses"]["rejected"] == 1
    assert counts(report, "dishes") == {"soup": 1, "salad": 1, "curry": 0, "pasta": 0}


# --- F-014 rows that cannot be attributed ---------------------------------------------


def test_missing_respondent_id_rejected(run, tmp_path):
    rows = [*THREE, resp("", lunch="yes"), resp("", lunch="yes")]
    report = report_for(run, tmp_path, rows)
    assert report["responses"] == {"read": 5, "counted": 3, "duplicates": 0, "rejected": 2}
    assert counts(report, "lunch")["yes"] == 2


@pytest.mark.parametrize("stamp", ["", "yesterday", "04/03/2031 09:00", "2031-02-30T09:00:00"])
def test_bad_timestamp_rejected(run, tmp_path, stamp):
    rows = [*THREE, {"respondent_id": "R-04", "submitted_at": stamp, "lunch": "yes"}]
    report = report_for(run, tmp_path, rows)
    assert report["responses"] == {"read": 4, "counted": 3, "duplicates": 0, "rejected": 1}
    assert counts(report, "lunch")["yes"] == 2


# --- F-015 one response per respondent ------------------------------------------------


def test_latest_submission_wins(run, tmp_path):
    rows = [
        resp("R-01", minute=30, lunch="no"),
        resp("R-02", minute=5, lunch="yes"),
        resp("R-01", minute=10, lunch="yes"),
        resp("R-01", minute=20, lunch="sometimes"),
    ]
    report = report_for(run, tmp_path, rows)
    assert report["responses"] == {"read": 4, "counted": 2, "duplicates": 2, "rejected": 0}
    assert counts(report, "lunch") == {"yes": 1, "no": 1, "sometimes": 0}


def test_duplicate_across_files(run, tmp_path):
    write_csv(tmp_path / "monday.csv", [resp("R-01", 5, lunch="yes"), resp("R-02", 6, lunch="no")])
    write_csv(tmp_path / "tuesday.csv", [resp("R-03", 7, lunch="no"), resp("R-01", 40, lunch="no")])
    report = tally(run, files=("monday.csv", "tuesday.csv"))
    assert report["responses"] == {"read": 4, "counted": 3, "duplicates": 1, "rejected": 0}
    assert counts(report, "lunch") == {"yes": 0, "no": 3, "sometimes": 0}


# --- F-016 a rejected resubmission ----------------------------------------------------


def test_invalid_resubmission_does_not_replace_valid(run, tmp_path):
    rows = [
        resp("R-01", minute=5, lunch="yes", rating="4"),
        resp("R-01", minute=50, lunch="maybe", rating="1"),
    ]
    report = report_for(run, tmp_path, rows)
    assert report["responses"] == {"read": 2, "counted": 1, "duplicates": 0, "rejected": 1}
    assert counts(report, "lunch")["yes"] == 1
    assert question(report, "rating")["mean"] == 4.0


# --- F-017 weighting ------------------------------------------------------------------

WEIGHTED = [*COLUMNS, "weight"]


def test_weighted_counts_and_percent(run, tmp_path):
    rows = [
        resp("R-01", lunch="yes", rating="5", weight="1.5"),
        resp("R-02", lunch="no", rating="1", weight="0.5"),
        resp("R-03", lunch="yes", weight="2"),
    ]
    report = report_for(run, tmp_path, rows, "--weighted", columns=WEIGHTED)
    assert report["weighted"] is True
    # The row totals stay in rows; everything tallied is in weight.
    assert report["responses"] == {"read": 3, "counted": 3, "duplicates": 0, "rejected": 0}
    assert question(report, "lunch")["answered"] == 4.0
    assert counts(report, "lunch") == {"yes": 3.5, "no": 0.5, "sometimes": 0.0}
    assert percents(report, "lunch") == {"yes": 87.5, "no": 12.5, "sometimes": 0.0}
    assert question(report, "rating")["answered"] == 2.0
    assert question(report, "rating")["mean"] == 4.0


def test_unweighted_ignores_weight_column(run, tmp_path):
    rows = [
        resp("R-01", lunch="yes", weight="1.5"),
        resp("R-02", lunch="no", weight="heavy"),
        resp("R-03", lunch="yes", weight=""),
    ]
    report = report_for(run, tmp_path, rows, columns=WEIGHTED)
    assert report["weighted"] is False
    assert report["responses"]["rejected"] == 0
    assert counts(report, "lunch") == {"yes": 2, "no": 1, "sometimes": 0}


# --- F-018 weights that cannot be used ------------------------------------------------


@pytest.mark.parametrize("weight", ["", "0", "-1", "heavy"])
def test_bad_weight_rejected(run, tmp_path, weight):
    rows = [resp("R-01", lunch="yes", weight="2"), resp("R-02", lunch="no", weight=weight)]
    report = report_for(run, tmp_path, rows, "--weighted", columns=WEIGHTED)
    assert report["responses"] == {"read": 2, "counted": 1, "duplicates": 0, "rejected": 1}
    assert counts(report, "lunch") == {"yes": 2.0, "no": 0.0, "sometimes": 0.0}


# --- F-019 the rejects file -----------------------------------------------------------


def test_rejects_file_lists_reasons(run, tmp_path):
    write_csv(tmp_path / "monday.csv", [resp("R-01", lunch="yes"), resp("", lunch="no")])
    write_csv(
        tmp_path / "tuesday.csv",
        [
            {"respondent_id": "R-02", "submitted_at": "soon", "lunch": "no"},
            resp("R-03", lunch="yes"),
            resp("R-04", lunch="yes", rating="7"),
        ],
    )
    report = tally(run, "--rejects", "rejects.csv", files=("monday.csv", "tuesday.csv"))
    assert report["responses"]["rejected"] == 3
    with open(tmp_path / "rejects.csv", newline="") as f:
        rows = list(csv.reader(f))
    assert rows[0] == ["file", "row", "respondent_id", "reason"]
    assert sorted(rows[1:]) == [
        ["monday.csv", "2", "", "missing_id"],
        ["tuesday.csv", "1", "R-02", "bad_timestamp"],
        ["tuesday.csv", "3", "R-04", "bad_answer:rating"],
    ]


# --- F-020 input files that cannot be used ----------------------------------------------


def test_missing_response_file_fails(run, tmp_path):
    write_csv(tmp_path / "responses.csv", THREE)
    res = run("tally", "--survey", "survey.json", "responses.csv", "wednesday.csv")
    assert res.returncode == 1
    assert "wednesday.csv" in res.stderr
    assert res.stdout == ""


def test_missing_question_column_fails(run, tmp_path):
    write_csv(tmp_path / "responses.csv", THREE)
    without = [c for c in COLUMNS if c != "rating"]
    write_csv(tmp_path / "partial.csv", [resp("R-09", lunch="no")], columns=without)
    res = run("tally", "--survey", "survey.json", "responses.csv", "partial.csv")
    assert res.returncode == 1
    assert "partial.csv" in res.stderr
    assert res.stdout == ""


# --- F-021 (goal-implied) a repeated option is one choice --------------------------------


def test_repeated_option_counts_once(run, tmp_path):
    rows = [resp("R-01", dishes="soup;soup"), resp("R-02", dishes="soup")]
    report = report_for(run, tmp_path, rows)
    assert counts(report, "dishes")["soup"] == 2
    assert percents(report, "dishes")["soup"] == 100.0


def test_repeated_option_is_not_an_extra_choice(run, tmp_path):
    rows = [resp("R-01", dishes="soup;curry;soup")]
    report = report_for(run, tmp_path, rows)
    assert report["responses"] == {"read": 1, "counted": 1, "duplicates": 0, "rejected": 0}
    assert counts(report, "dishes") == {"soup": 1, "salad": 0, "curry": 1, "pasta": 0}


# --- F-022 (goal-implied) quoted CSV fields ---------------------------------------------


def test_comma_in_text_answer_keeps_columns(run, tmp_path):
    columns = ["respondent_id", "submitted_at", "lunch", "comment", "dishes", "rating"]
    rows = [
        resp("R-01", lunch="yes", comment="Good, but slow at noon", dishes="curry", rating="4"),
        resp("R-02", lunch="no", comment='The "daily special" never changes', rating="2"),
    ]
    report = report_for(run, tmp_path, rows, columns=columns)
    assert report["responses"] == {"read": 2, "counted": 2, "duplicates": 0, "rejected": 0}
    assert counts(report, "dishes")["curry"] == 1
    assert question(report, "rating")["mean"] == 3.0
    assert question(report, "comment")["answered"] == 2


def test_line_break_in_text_answer(run, tmp_path):
    columns = ["respondent_id", "submitted_at", "lunch", "comment", "dishes", "rating"]
    rows = [
        resp("R-01", lunch="yes", comment="Two things:\n1. queues\n2. prices", rating="4"),
        resp("R-02", lunch="no", rating="2"),
    ]
    report = report_for(run, tmp_path, rows, columns=columns)
    assert report["responses"] == {"read": 2, "counted": 2, "duplicates": 0, "rejected": 0}
    assert counts(report, "lunch") == {"yes": 1, "no": 1, "sometimes": 0}
    assert question(report, "rating")["mean"] == 3.0


# --- F-023 (goal-implied) spreadsheet exports start with a byte-order mark ----------------


def test_file_with_byte_order_mark_tallies(run, tmp_path):
    write_csv(tmp_path / "responses.csv", THREE, encoding="utf-8-sig")
    assert (tmp_path / "responses.csv").read_bytes().startswith(b"\xef\xbb\xbf")
    report = tally(run)
    assert report["responses"] == {"read": 3, "counted": 3, "duplicates": 0, "rejected": 0}
    assert counts(report, "lunch") == {"yes": 2, "no": 1, "sometimes": 0}


# --- F-024 (goal-implied) stray spaces around values --------------------------------------


def test_padded_answer_matches_option(run, tmp_path):
    rows = [resp("R-01", lunch=" yes", dishes="soup; curry ", rating="4 ")]
    report = report_for(run, tmp_path, rows)
    assert report["responses"] == {"read": 1, "counted": 1, "duplicates": 0, "rejected": 0}
    assert counts(report, "lunch")["yes"] == 1
    assert counts(report, "dishes") == {"soup": 1, "salad": 0, "curry": 1, "pasta": 0}
    assert question(report, "rating")["mean"] == 4.0


def test_padded_respondent_id_is_one_respondent(run, tmp_path):
    rows = [resp("R-01", minute=5, lunch="yes"), resp(" R-01 ", minute=20, lunch="no")]
    report = report_for(run, tmp_path, rows)
    assert report["responses"] == {"read": 2, "counted": 1, "duplicates": 1, "rejected": 0}
    assert counts(report, "lunch") == {"yes": 0, "no": 1, "sometimes": 0}
