"""ledgerly, as a plausible but naive build would write it.

Used only as a script for the mock builder. It handles the everyday cases but:
  - lets any number of ledger entries match the same bank row (goal-implied F-021),
  - skips rows whose amount or date it cannot parse (goal-implied F-022),
  - converts a currency with no rate at 1.0 (goal-implied F-023),
  - ignores duplicates when choosing the exit code (must F-011),
  - lists unmatched bank references sorted, not in file order (must F-013),
  - lets a missing file end in a traceback (must F-015),
  - only matches bank rows dated on or after the ledger entry (should F-005),
  - takes the first candidate bank row, not the closest (should F-006),
  - rounds conversions with float `round` (should F-009),
  - accepts a negative window (should F-016),
  - chokes on a byte-order mark (should F-020).
"""

import argparse
import csv
import json
import sys
from datetime import date


def read(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def parse(rows, key, label):
    items = []
    for row in rows:
        try:
            items.append(
                {
                    "key": row[key],
                    "day": date.fromisoformat(row["date"]),
                    "amount": float(row["amount"]),
                    "label": row[label],
                    "currency": row.get("currency", "").upper(),
                }
            )
        except ValueError:
            continue
    return items


def main():
    parser = argparse.ArgumentParser(prog="ledgerly")
    sub = parser.add_subparsers(dest="command", required=True)
    rec = sub.add_parser("reconcile")
    rec.add_argument("--ledger", required=True)
    rec.add_argument("--bank", required=True)
    rec.add_argument("--base", default="EUR")
    rec.add_argument("--rate", action="append", default=[])
    rec.add_argument("--window", type=int, default=3)
    rec.add_argument("--format", choices=("text", "json"), default="text")
    rec.add_argument("--out")
    args = parser.parse_args()

    rates = {}
    for item in args.rate:
        try:
            code, value = item.split("=")
            rates[code.upper()] = float(value)
        except ValueError:
            print(f"error: invalid rate: {item}", file=sys.stderr)
            sys.exit(2)

    ledger, duplicates, seen = [], [], set()
    for entry in parse(read(args.ledger), "id", "payee"):
        if entry["currency"] != args.base:
            entry["amount"] = round(entry["amount"] * rates.get(entry["currency"], 1.0), 2)
        if entry["key"] in seen:
            duplicates.append(entry["key"])
            continue
        seen.add(entry["key"])
        ledger.append(entry)
    bank = parse(read(args.bank), "ref", "description")

    matched, ledger_only, matched_refs = [], [], set()
    for entry in ledger:
        for row in bank:
            gap = (row["day"] - entry["day"]).days
            if row["amount"] == entry["amount"] and 0 <= gap <= args.window:
                matched.append((entry, row))
                matched_refs.add(row["key"])
                break
        else:
            ledger_only.append(entry)
    by_ref = {row["key"]: row for row in bank}
    bank_only = [by_ref[ref] for ref in sorted(set(by_ref) - matched_refs)]
    ledger_total = sum(e["amount"] for e in ledger)
    bank_total = sum(b["amount"] for b in bank)

    if args.format == "json":
        text = json.dumps(
            {
                "matched": [
                    {"ledger_id": e["key"], "bank_ref": b["key"], "amount": f"{e['amount']:.2f}"}
                    for e, b in matched
                ],
                "unmatched_ledger": [e["key"] for e in ledger_only],
                "unmatched_bank": [b["key"] for b in bank_only],
                "duplicates": duplicates,
                "totals": {
                    "ledger": f"{ledger_total:.2f}",
                    "bank": f"{bank_total:.2f}",
                    "difference": f"{ledger_total - bank_total:.2f}",
                },
            },
            indent=2,
        )
    else:
        lines = [
            f"matched: {len(matched)}",
            f"unmatched ledger: {len(ledger_only)}",
            f"unmatched bank: {len(bank_only)}",
            f"duplicates: {len(duplicates)}",
            f"difference: {ledger_total - bank_total:.2f}",
        ]
        for tag, items in (("LEDGER", ledger_only), ("BANK", bank_only)):
            for i in items:
                lines.append(f"{tag}\t{i['key']}\t{i['day']}\t{i['amount']:.2f}\t{i['label']}")
        lines += [f"DUPLICATE\t{key}" for key in duplicates]
        text = "\n".join(lines)

    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text + "\n")
    else:
        print(text)
    sys.exit(1 if ledger_only or bank_only else 0)


if __name__ == "__main__":
    main()
