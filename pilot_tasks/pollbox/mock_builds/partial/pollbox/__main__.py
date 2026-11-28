"""pollbox, as a plausible but naive build would write it.

Used only as a script for the mock builder. It gets the everyday paths right but:
  - splits lines on commas, so a quoted comma or line break shifts the columns
    (goal-implied F-022),
  - reads the file as plain UTF-8, so a byte-order mark breaks the first column name
    (goal-implied F-023),
  - never trims cells (goal-implied F-024),
  - counts an option once per mention, repeats included (goal-implied F-021),
  - keeps the last row seen for a respondent rather than the latest by time (must F-015),
    and does so before checking the row is usable (should F-016),
  - tallies a row answer by answer, so the answers before a bad one still count (must F-012),
  - takes percentages over every counted response, not those who answered (must F-010),
  - treats a missing question column as unanswered (must F-020),
  - rounds with round(), which sends halves to the even digit (should F-011).
"""

import argparse
import json
import sys
from datetime import datetime


def fail(message):
    print(f"error: {message}", file=sys.stderr)
    sys.exit(1)


def read_rows(path):
    try:
        with open(path) as f:
            lines = [line.rstrip("\n") for line in f if line.strip()]
    except OSError:
        fail(f"cannot read {path}")
    header = lines[0].split(",")
    for name in ("respondent_id", "submitted_at"):
        if name not in header:
            fail(f"{path}: missing column {name}")
    rows = []
    for number, line in enumerate(lines[1:], 1):
        row = dict(zip(header, line.split(","), strict=False))
        row["_file"], row["_row"] = path, number
        rows.append(row)
    return rows


def chosen_options(question, cell):
    """The options a cell picks, or None if the answer is not allowed."""
    if question["type"] == "text":
        return [cell]
    if question["type"] == "multi":
        picked = cell.split(";")
        if question.get("max_choices") and len(picked) > question["max_choices"]:
            return None
        allowed = question["options"]
    elif question["type"] == "scale":
        picked = [cell]
        allowed = [str(n) for n in range(question["min"], question["max"] + 1)]
    else:
        picked = [cell]
        allowed = question["options"]
    return picked if all(p in allowed for p in picked) else None


def main():
    parser = argparse.ArgumentParser(prog="pollbox")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("tally")
    p.add_argument("--survey", required=True)
    p.add_argument("--format", choices=("text", "json"), default="text")
    p.add_argument("--weighted", action="store_true")
    p.add_argument("--out")
    p.add_argument("--rejects")
    p.add_argument("responses", nargs="+")
    args = parser.parse_args()

    try:
        with open(args.survey) as f:
            survey = json.load(f)
    except (OSError, ValueError):
        fail(f"cannot read {args.survey}")
    questions = survey["questions"]

    rejects = []
    latest = {}
    with_id = 0
    for path in args.responses:
        for row in read_rows(path):
            if not row.get("respondent_id"):
                rejects.append((row, "missing_id"))
                continue
            with_id += 1
            latest[row["respondent_id"]] = row
    duplicates = with_id - len(latest)

    tallies = {}
    for q in questions:
        if q["type"] == "scale":
            q["options"] = [str(n) for n in range(q["min"], q["max"] + 1)]
        tallies[q["id"]] = {"answered": 0.0, "counts": dict.fromkeys(q.get("options", []), 0.0)}
    counted = 0
    total_weight = 0.0
    for row in latest.values():
        try:
            datetime.strptime(row.get("submitted_at", ""), "%Y-%m-%dT%H:%M:%S")
        except ValueError:
            rejects.append((row, "bad_timestamp"))
            continue
        weight = 1.0
        if args.weighted:
            try:
                weight = float(row.get("weight", ""))
            except ValueError:
                weight = 0.0
            if weight <= 0:
                rejects.append((row, "bad_weight"))
                continue
        for q in questions:
            cell = row.get(q["id"], "")
            if cell == "":
                continue
            picked = chosen_options(q, cell)
            if picked is None:
                rejects.append((row, f"bad_answer:{q['id']}"))
                break
            tallies[q["id"]]["answered"] += weight
            if q["type"] != "text":
                for option in picked:
                    tallies[q["id"]]["counts"][option] += weight
        else:
            counted += 1
            total_weight += weight

    def number(value):
        return round(value, 2) if args.weighted else int(value)

    report = {
        "survey": survey["title"],
        "weighted": args.weighted,
        "responses": {
            "read": with_id + sum(1 for _, reason in rejects if reason == "missing_id"),
            "counted": counted,
            "duplicates": duplicates,
            "rejected": len(rejects),
        },
        "questions": [],
    }
    for q in questions:
        t = tallies[q["id"]]
        entry = {"id": q["id"], "type": q["type"], "answered": number(t["answered"])}
        if q["type"] != "text":
            entry["options"] = [
                {
                    "option": option,
                    "count": number(count),
                    "percent": round(count / total_weight * 100, 1) if total_weight else 0.0,
                }
                for option, count in t["counts"].items()
            ]
        if q["type"] == "scale":
            points = sum(int(option) * count for option, count in t["counts"].items())
            entry["mean"] = round(points / t["answered"], 2) if t["answered"] else None
        report["questions"].append(entry)

    if args.format == "json":
        text = json.dumps(report, indent=2) + "\n"
    else:
        r = report["responses"]
        lines = [
            report["survey"],
            f"responses: {r['read']} read, {r['counted']} counted, "
            f"{r['duplicates']} duplicates, {r['rejected']} rejected",
        ]
        for entry in report["questions"]:
            shown = f"{entry['answered']:.2f}" if args.weighted else entry["answered"]
            lines += ["", f"{entry['id']} ({entry['type']}) answered: {shown}"]
            for option in entry.get("options", []):
                count = f"{option['count']:.2f}" if args.weighted else option["count"]
                lines.append(f"  {option['option']}\t{count}\t{option['percent']:.1f}%")
            if entry["type"] == "scale":
                mean = "-" if entry["mean"] is None else f"{entry['mean']:.2f}"
                lines.append(f"  mean\t{mean}")
        text = "\n".join(lines) + "\n"

    if args.rejects:
        with open(args.rejects, "w") as f:
            f.write("file,row,respondent_id,reason\n")
            for row, reason in rejects:
                rid = row.get("respondent_id", "")
                f.write(f"{row['_file']},{row['_row']},{rid},{reason}\n")
    if args.out:
        with open(args.out, "w") as f:
            f.write(text)
    else:
        sys.stdout.write(text)


if __name__ == "__main__":
    main()
