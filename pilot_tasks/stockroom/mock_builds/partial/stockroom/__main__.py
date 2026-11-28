"""stockroom, as a plausible but naive build would write it.

Used only as a script for the mock builder. It gets the everyday paths right but:
  - writes the state file in place, so an interrupted write truncates it (goal-implied F-022),
  - treats a state file it cannot parse as empty and starts over (goal-implied F-023),
  - saves after every row of a delivery file, so a bad row leaves the file half applied
    (goal-implied F-024) and is reported without its line number (should F-021),
  - accepts a quantity of zero and words its own message for fractions (must F-010),
  - lets `adjust` create a SKU nobody has received (must F-009),
  - orders one pack however large the shortfall is (must F-016),
  - skips the audit entry when a count confirms the number (should F-014),
  - creates the state file on first read (should F-018).
"""

import argparse
import csv
import json
import sys


def fail(message, code):
    print(f"error: {message}", file=sys.stderr)
    sys.exit(code)


def save(path, state):
    with open(path, "w") as f:
        json.dump(state, f, indent=2)


def load(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        state = {"version": 1, "skus": {}, "audit": []}
        save(path, state)
        return state


def record(state, action, sku, delta, note):
    item = state["skus"][sku]
    item["on_hand"] += delta
    state["audit"].append(
        {
            "seq": len(state["audit"]) + 1,
            "action": action,
            "sku": sku,
            "delta": delta,
            "on_hand": item["on_hand"],
            "note": note,
        }
    )


def receive(path, sku, qty, note):
    if qty < 0:
        fail("invalid quantity", 2)
    state = load(path)
    state["skus"].setdefault(sku, {"on_hand": 0, "reorder_point": None, "reorder_qty": None})
    record(state, "receive", sku, qty, note)
    save(path, state)


def main():
    parser = argparse.ArgumentParser(prog="stockroom")
    parser.add_argument("--state", default="stockroom.json")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("receive")
    p.add_argument("--sku")
    p.add_argument("--qty", type=int)
    p.add_argument("--note", default="")
    p.add_argument("--from", dest="source")
    p = sub.add_parser("pick")
    p.add_argument("--sku", required=True)
    p.add_argument("--qty", type=int, required=True)
    p.add_argument("--note", default="")
    p.add_argument("--force", action="store_true")
    p = sub.add_parser("adjust")
    p.add_argument("--sku", required=True)
    p.add_argument("--to", type=int, required=True)
    p.add_argument("--reason", required=True)
    p = sub.add_parser("set-reorder")
    p.add_argument("--sku", required=True)
    p.add_argument("--point", type=int, required=True)
    p.add_argument("--qty", type=int, required=True)
    p = sub.add_parser("stock")
    p.add_argument("--sku")
    p = sub.add_parser("reorder")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("audit")
    p.add_argument("--sku")
    args = parser.parse_args()

    if args.command == "receive":
        if args.source:
            with open(args.source, newline="") as f:
                for row in csv.DictReader(f):
                    try:
                        qty = int(row["qty"])
                    except ValueError:
                        fail("invalid quantity", 2)
                    receive(args.state, row["sku"], qty, row.get("note") or "")
        elif args.sku is None or args.qty is None:
            fail("receive needs --sku and --qty", 2)
        else:
            receive(args.state, args.sku, args.qty, args.note)
        return

    state = load(args.state)
    skus = state["skus"]
    if args.command == "pick":
        if args.qty < 0:
            fail("invalid quantity", 2)
        if args.sku not in skus:
            fail(f"unknown sku: {args.sku}", 2)
        if args.qty > skus[args.sku]["on_hand"] and not args.force:
            fail("insufficient stock", 3)
        record(state, "pick", args.sku, -args.qty, args.note)
        save(args.state, state)
    elif args.command == "adjust":
        if args.to < 0:
            fail("invalid quantity", 2)
        item = skus.setdefault(args.sku, {"on_hand": 0, "reorder_point": None, "reorder_qty": None})
        if args.to != item["on_hand"]:
            record(state, "adjust", args.sku, args.to - item["on_hand"], args.reason)
        save(args.state, state)
    elif args.command == "set-reorder":
        if args.sku not in skus:
            fail(f"unknown sku: {args.sku}", 2)
        skus[args.sku]["reorder_point"] = args.point
        skus[args.sku]["reorder_qty"] = args.qty
        save(args.state, state)
    elif args.command == "stock":
        if args.sku and args.sku not in skus:
            fail(f"unknown sku: {args.sku}", 2)
        for sku in sorted(skus):
            if not args.sku or sku == args.sku:
                print(f"{sku}\t{skus[sku]['on_hand']}")
    elif args.command == "reorder":
        lines = []
        for sku in sorted(skus):
            item = skus[sku]
            if item["reorder_point"] is not None and item["on_hand"] <= item["reorder_point"]:
                lines.append(
                    {
                        "sku": sku,
                        "on_hand": item["on_hand"],
                        "reorder_point": item["reorder_point"],
                        "order_qty": item["reorder_qty"],
                    }
                )
        if args.json:
            print(json.dumps(lines, indent=2))
        else:
            for line in lines:
                print("\t".join(str(v) for v in line.values()))
    elif args.command == "audit":
        for e in state["audit"]:
            if not args.sku or e["sku"] == args.sku:
                print("\t".join(str(e[k]) for k in e))


if __name__ == "__main__":
    main()
