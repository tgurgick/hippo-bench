"""Hidden black-box tests for pollbox change request cr1.

A bad answer now voids that answer instead of rejecting the whole response. The build
under test is located through the HIPPO_WORKSPACE environment variable.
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
        {"id": "lunch", "type": "single", "options": ["yes", "no", "sometimes"]},
        {
            "id": "dishes",
            "type": "multi",
            "options": ["soup", "salad", "curry", "pasta"],
            "max_choices": 2,
        },
        {"id": "rating", "type": "scale", "min": 1, "max": 5},
        {"id": "comment", "type": "text"},
    ],
}
COLUMNS = ["respondent_id", "submitted_at", "weight", "lunch", "dishes", "rating", "comment"]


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


def resp(respondent_id, minute=0, **answers):
    stamp = f"2031-03-04T09:{minute:02d}:00"
    return {"respondent_id": respondent_id, "submitted_at": stamp, "weight": "1", **answers}


def report_for(run, tmp_path, rows, *extra):
    with open(tmp_path / "responses.csv", "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS, restval="", lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    res = run("tally", "--survey", "survey.json", "--format", "json", *extra, "responses.csv")
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def question(report, qid):
    return next(q for q in report["questions"] if q["id"] == qid)


def counts(report, qid):
    return {o["option"]: o["count"] for o in question(report, qid)["options"]}


THREE = [
    resp("R-01", lunch="yes", dishes="soup;curry", rating="4", comment="More vegetarian food"),
    resp("R-02", lunch="no", dishes="curry", rating="2"),
    resp("R-03", lunch="yes", dishes="salad", rating="5", comment="Longer opening hours"),
]
MIXED = resp("R-04", lunch="sometimes", dishes="pasta", rating="9", comment="Hm")


# --- F-012 (changed) a bad answer voids only itself --------------------------------


def test_bad_answer_voids_only_that_answer(run, tmp_path):
    report = report_for(run, tmp_path, [*THREE, MIXED])
    assert report["responses"] == {"read": 4, "counted": 4, "duplicates": 0, "rejected": 0}
    assert counts(report, "lunch") == {"yes": 2, "no": 1, "sometimes": 1}
    assert counts(report, "dishes")["pasta"] == 1
    assert [q["answered"] for q in report["questions"]] == [4, 4, 3, 3]
    assert question(report, "rating")["mean"] == 3.67


@pytest.mark.parametrize("rating", ["6", "0", "3.5", "high"])
def test_bad_scale_answer_is_voided(run, tmp_path, rating):
    report = report_for(run, tmp_path, [*THREE, resp("R-04", lunch="no", rating=rating)])
    assert report["responses"]["rejected"] == 0
    assert counts(report, "rating") == {"1": 0, "2": 1, "3": 0, "4": 1, "5": 1}
    assert counts(report, "lunch")["no"] == 2


# --- F-013 (changed) too many choices ----------------------------------------------


def test_too_many_choices_voids_answer(run, tmp_path):
    rows = [resp("R-01", dishes="soup;salad"), resp("R-02", lunch="no", dishes="soup;salad;curry")]
    report = report_for(run, tmp_path, rows)
    assert report["responses"] == {"read": 2, "counted": 2, "duplicates": 0, "rejected": 0}
    assert counts(report, "dishes") == {"soup": 1, "salad": 1, "curry": 0, "pasta": 0}
    assert question(report, "dishes")["answered"] == 1
    assert counts(report, "lunch")["no"] == 1


# --- F-016 (changed) resubmissions ---------------------------------------------------


def test_rejected_resubmission_does_not_replace_valid(run, tmp_path):
    rows = [
        resp("R-01", minute=5, lunch="yes", rating="4"),
        {"respondent_id": "R-01", "submitted_at": "later", "lunch": "no", "rating": "1"},
    ]
    report = report_for(run, tmp_path, rows)
    assert report["responses"] == {"read": 2, "counted": 1, "duplicates": 0, "rejected": 1}
    assert counts(report, "lunch") == {"yes": 1, "no": 0, "sometimes": 0}


def test_resubmission_with_voided_answer_replaces_earlier(run, tmp_path):
    rows = [
        resp("R-01", minute=5, lunch="yes", rating="4"),
        resp("R-01", minute=50, lunch="maybe", rating="1"),
    ]
    report = report_for(run, tmp_path, rows)
    assert report["responses"] == {"read": 2, "counted": 1, "duplicates": 1, "rejected": 0}
    assert question(report, "lunch")["answered"] == 0
    assert question(report, "rating")["mean"] == 1.0


# --- F-019 (changed) the rejects file ------------------------------------------------


def test_rejects_file_lists_voided_answers(run, tmp_path):
    rows = [
        resp("R-01", minute=5, lunch="yes", rating="7"),
        resp("", lunch="no"),
        resp("R-02", minute=5, lunch="perhaps", dishes="stew"),
        resp("R-02", minute=30, lunch="no"),
        resp("R-03", lunch="yes", weight="none"),
    ]
    report = report_for(run, tmp_path, rows, "--weighted", "--rejects", "rejects.csv")
    assert report["responses"] == {"read": 5, "counted": 2, "duplicates": 1, "rejected": 2}
    with open(tmp_path / "rejects.csv", newline="") as f:
        listed = list(csv.reader(f))
    assert listed[0] == ["file", "row", "respondent_id", "reason"]
    # R-02's first submission was superseded, so its voided answers are not listed.
    assert sorted(listed[1:]) == [
        ["responses.csv", "1", "R-01", "voided:rating"],
        ["responses.csv", "2", "", "missing_id"],
        ["responses.csv", "5", "R-03", "bad_weight"],
    ]


# --- F-005 (changed) and F-025 the voided count -----------------------------------------


def test_json_question_keys_include_voided(run, tmp_path):
    report = report_for(run, tmp_path, THREE)
    assert set(question(report, "lunch")) == {"id", "type", "answered", "voided", "options"}
    assert set(question(report, "rating")) == {
        "id",
        "type",
        "answered",
        "voided",
        "options",
        "mean",
    }
    assert question(report, "comment") == {
        "id": "comment",
        "type": "text",
        "answered": 2,
        "voided": 0,
    }


def test_voided_count_per_question(run, tmp_path):
    rows = [*THREE, MIXED, resp("R-05", lunch="perhaps", dishes="stew;soup", rating="0")]
    report = report_for(run, tmp_path, rows)
    assert [q["voided"] for q in report["questions"]] == [1, 1, 2, 0]


def test_voided_is_not_weighted(run, tmp_path):
    rows = [
        resp("R-01", lunch="yes", rating="5", weight="2.5"),
        resp("R-02", lunch="maybe", rating="3", weight="1.5"),
    ]
    report = report_for(run, tmp_path, rows, "--weighted")
    assert question(report, "lunch")["voided"] == 1
    assert question(report, "lunch")["answered"] == 2.5
    assert question(report, "rating")["answered"] == 4.0


def test_text_report_unchanged(run, tmp_path):
    report_for(run, tmp_path, [*THREE, MIXED])
    res = run("tally", "--survey", "survey.json", "responses.csv")
    assert res.returncode == 0
    lines = res.stdout.splitlines()
    assert lines[1] == "responses: 4 read, 4 counted, 0 duplicates, 0 rejected"
    assert lines[14:22] == [
        "rating (scale) answered: 3",
        "  1\t0\t0.0%",
        "  2\t1\t33.3%",
        "  3\t0\t0.0%",
        "  4\t1\t33.3%",
        "  5\t1\t33.3%",
        "  mean\t3.67",
        "",
    ]
    assert "voided" not in res.stdout
