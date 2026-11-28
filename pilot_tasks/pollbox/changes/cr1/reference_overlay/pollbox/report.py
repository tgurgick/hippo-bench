"""Tallying counted responses and rendering the report."""

from decimal import ROUND_HALF_UP, Decimal


def _rounded(value, places):
    return float(value.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP))


def _count(value, weighted):
    return _rounded(value, 2) if weighted else int(value)


def _percent(count, answered):
    return _rounded(count * 100 / answered, 1) if answered else 0.0


def tally_question(question, responses, weighted):
    qid = question["id"]
    answering = [r for r in responses if r["answers"][qid]]
    answered = sum((r["weight"] for r in answering), Decimal(0))
    entry = {"id": qid, "type": question["type"], "answered": _count(answered, weighted)}
    # A number of responses, never weighted: it says how many answers were thrown away.
    entry["voided"] = sum(1 for r in responses if qid in r["voided"])
    if question["type"] == "text":
        return entry
    entry["options"] = []
    for option in question["options"]:
        count = sum((r["weight"] for r in answering if option in r["answers"][qid]), Decimal(0))
        entry["options"].append(
            {
                "option": option,
                "count": _count(count, weighted),
                "percent": _percent(count, answered),
            }
        )
    if question["type"] == "scale":
        total = sum((r["weight"] * int(r["answers"][qid][0]) for r in answering), Decimal(0))
        entry["mean"] = _rounded(total / answered, 2) if answered else None
    return entry


def tally(survey, responses, totals, weighted):
    return {
        "survey": survey["title"],
        "weighted": weighted,
        "responses": totals,
        "questions": [tally_question(q, responses, weighted) for q in survey["questions"]],
    }


def render_text(report):
    def number(value):
        return f"{value:.2f}" if report["weighted"] else str(value)

    totals = report["responses"]
    lines = [
        report["survey"],
        f"responses: {totals['read']} read, {totals['counted']} counted, "
        f"{totals['duplicates']} duplicates, {totals['rejected']} rejected",
    ]
    for question in report["questions"]:
        lines.append("")
        lines.append(
            f"{question['id']} ({question['type']}) answered: {number(question['answered'])}"
        )
        for option in question.get("options", []):
            lines.append(
                f"  {option['option']}\t{number(option['count'])}\t{option['percent']:.1f}%"
            )
        if question["type"] == "scale":
            mean = "-" if question["mean"] is None else f"{question['mean']:.2f}"
            lines.append(f"  mean\t{mean}")
    return "\n".join(lines) + "\n"
