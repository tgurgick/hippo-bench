"""Loading the survey definition."""

import json

TYPES = ("single", "multi", "scale", "text")


class InputError(Exception):
    """An input file cannot be used: exit code 1."""


def _question(raw):
    question = {"id": str(raw["id"]), "type": raw["type"]}
    if question["type"] not in TYPES:
        raise ValueError(f"unknown question type {question['type']!r}")
    if question["type"] in ("single", "multi"):
        question["options"] = [str(option) for option in raw["options"]]
        if not question["options"]:
            raise ValueError(f"question {question['id']} has no options")
    if question["type"] == "multi":
        question["max_choices"] = raw.get("max_choices")
    if question["type"] == "scale":
        low, high = int(raw["min"]), int(raw["max"])
        if low >= high:
            raise ValueError(f"question {question['id']} has an empty scale")
        # A scale is tallied like a choice between its whole-number points.
        question["options"] = [str(point) for point in range(low, high + 1)]
    return question


def load_survey(path):
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
    except OSError as e:
        raise InputError(f"{path}: {e.strerror}") from None
    except ValueError:
        raise InputError(f"{path}: not valid JSON") from None
    try:
        survey = {"title": str(raw["title"]), "questions": [_question(q) for q in raw["questions"]]}
    except (KeyError, TypeError, ValueError) as e:
        raise InputError(f"{path}: bad survey definition ({e})") from None
    ids = [q["id"] for q in survey["questions"]]
    if not ids or len(set(ids)) != len(ids):
        raise InputError(f"{path}: question ids must be present and unique")
    return survey
