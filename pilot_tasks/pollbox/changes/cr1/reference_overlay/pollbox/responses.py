"""Reading response files: validation, then one response per respondent."""

import csv
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation

from .survey import InputError

TIME_FORMAT = "%Y-%m-%dT%H:%M:%S"


def parse_answer(question, cell):
    """The options chosen in one cell, [] when it was skipped. ValueError if not allowed."""
    if cell == "":
        return []
    if question["type"] == "text":
        return [cell]
    if question["type"] == "multi":
        # Ticking a box twice is still one tick, so repeats collapse before the limit applies.
        chosen = list(dict.fromkeys(part.strip() for part in cell.split(";") if part.strip()))
        limit = question["max_choices"]
        if limit is not None and len(chosen) > limit:
            raise ValueError("too many choices")
    elif question["type"] == "scale":
        chosen = [str(int(cell))] if re.fullmatch(r"[0-9]+", cell) else [cell]
    else:
        chosen = [cell]
    if any(choice not in question["options"] for choice in chosen):
        raise ValueError("not an allowed answer")
    return chosen


def parse_weight(cell):
    try:
        weight = Decimal(cell)
    except InvalidOperation:
        raise ValueError("not a number") from None
    if not weight.is_finite() or weight <= 0:
        raise ValueError("not a positive number")
    return weight


def parse_row(cells, survey, weighted):
    """``(response, None)`` for a usable row, ``(None, reason)`` for a rejected one."""
    if not cells["respondent_id"]:
        return None, "missing_id"
    try:
        submitted = datetime.strptime(cells["submitted_at"], TIME_FORMAT)
    except ValueError:
        return None, "bad_timestamp"
    weight = Decimal(1)
    if weighted:
        try:
            weight = parse_weight(cells["weight"])
        except ValueError:
            return None, "bad_weight"
    answers, voided = {}, []
    for question in survey["questions"]:
        try:
            answers[question["id"]] = parse_answer(question, cells[question["id"]])
        except ValueError:
            # A bad answer voids that one question; the rest of the response still counts.
            answers[question["id"]] = []
            voided.append(question["id"])
    response = {
        "id": cells["respondent_id"],
        "at": submitted,
        "weight": weight,
        "answers": answers,
        "voided": voided,
    }
    return response, None


def read_rows(path, needed):
    """Each data row of a response file as a dict of trimmed cells, in file order."""
    try:
        # utf-8-sig drops the byte-order mark spreadsheet exports put before the header.
        with open(path, encoding="utf-8-sig", newline="") as f:
            reader = csv.reader(f)
            header = [name.strip() for name in next(reader, [])]
            for name in needed:
                if name not in header:
                    raise InputError(f"{path}: missing column {name}")
            rows = []
            for record in reader:
                if not any(cell.strip() for cell in record):
                    continue
                record = record + [""] * (len(header) - len(record))
                rows.append({name: record[i].strip() for i, name in enumerate(header)})
            return rows
    except OSError as e:
        raise InputError(f"{path}: {e.strerror}") from None
    except (UnicodeDecodeError, csv.Error) as e:
        raise InputError(f"{path}: not a readable CSV file ({e})") from None


def collect(paths, survey, weighted):
    """Read every file and return ``(responses to count, row totals, rejected rows)``.

    Rows are validated before duplicates are resolved, so a rejected resubmission never
    displaces an earlier usable response from the same respondent. A response with voided
    answers is usable, and does displace an earlier one.
    """
    needed = ["respondent_id", "submitted_at", *(q["id"] for q in survey["questions"])]
    if weighted:
        needed.append("weight")
    latest, rejects, read, usable = {}, [], 0, 0
    for path in paths:
        for number, cells in enumerate(read_rows(path, needed), 1):
            read += 1
            response, reason = parse_row(cells, survey, weighted)
            if response is None:
                rejects.append(
                    {
                        "file": path,
                        "row": number,
                        "respondent_id": cells["respondent_id"],
                        "reason": reason,
                    }
                )
                continue
            usable += 1
            response["file"], response["row"] = path, number
            current = latest.get(response["id"])
            if current is None or response["at"] >= current["at"]:
                latest[response["id"]] = response
    totals = {
        "read": read,
        "counted": len(latest),
        "duplicates": usable - len(latest),
        "rejected": len(rejects),
    }
    # Voided answers of counted responses are listed after the rejected rows.
    voided = [
        {
            "file": response["file"],
            "row": response["row"],
            "respondent_id": response["id"],
            "reason": f"voided:{qid}",
        }
        for response in latest.values()
        for qid in response["voided"]
    ]
    return list(latest.values()), totals, rejects + voided
