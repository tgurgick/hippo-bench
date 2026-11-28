"""slotbook, as a plausible but naive build would write it.

Used only as a script for the mock builder. It handles the everyday cases but:
  - starts from an empty state when the file is unreadable, then overwrites it
    (goal-implied F-021),
  - numbers bookings by counting them, so ids come round again (goal-implied F-022),
  - lets one client hold overlapping bookings (goal-implied F-023),
  - removes a slot that still has bookings (goal-implied F-024),
  - accepts times with a zone (must F-006),
  - refuses back-to-back slots (must F-010),
  - reports success when cancelling an unknown booking (must F-014),
  - misses a new slot that encloses an existing one (should F-011),
  - accepts `list --date` but ignores it (should F-017),
  - accepts a blank name (could F-020).
"""

import argparse
import json
import os
import sys
from datetime import datetime

FMT = "%Y-%m-%dT%H:%M"


def fail(message, code):
    print(f"error: {message}", file=sys.stderr)
    sys.exit(code)


def load(path):
    if not os.path.exists(path):
        return {"slots": [], "bookings": []}
    try:
        with open(path) as f:
            return json.load(f)
    except ValueError:
        return {"slots": [], "bookings": []}


def save(path, state):
    with open(path, "w") as f:
        json.dump(state, f, indent=2)


def parse_time(text):
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        fail(f"invalid time: {text}", 2)


def find_slot(state, slot_id):
    for slot in state["slots"]:
        if slot["id"] == slot_id:
            return slot
    fail(f"unknown slot: {slot_id}", 1)


def main():
    parser = argparse.ArgumentParser(prog="slotbook")
    parser.add_argument("--state", default="slotbook.json")
    sub = parser.add_subparsers(dest="command", required=True)
    add = sub.add_parser("add-slot")
    add.add_argument("--id", required=True)
    add.add_argument("--room", required=True)
    add.add_argument("--start", required=True)
    add.add_argument("--end", required=True)
    add.add_argument("--capacity", type=int, default=1)
    remove = sub.add_parser("remove-slot")
    remove.add_argument("--id", required=True)
    book = sub.add_parser("book")
    book.add_argument("--slot", required=True)
    book.add_argument("--name", required=True)
    cancel = sub.add_parser("cancel")
    cancel.add_argument("--booking", required=True)
    lst = sub.add_parser("list")
    lst.add_argument("--date")
    who = sub.add_parser("who")
    who.add_argument("--slot", required=True)
    args = parser.parse_args()

    state = load(args.state)
    slots, bookings = state["slots"], state["bookings"]

    if args.command == "add-slot":
        start, end = parse_time(args.start), parse_time(args.end)
        if end <= start:
            fail("end must be after start", 2)
        if any(s["id"] == args.id for s in slots):
            fail(f"slot exists: {args.id}", 1)
        new_start, new_end = start.strftime(FMT), end.strftime(FMT)
        for s in slots:
            if s["room"] != args.room:
                continue
            if s["start"] <= new_start <= s["end"] or s["start"] <= new_end <= s["end"]:
                fail(f"overlaps {s['id']}", 1)
        slots.append(
            {
                "id": args.id,
                "room": args.room,
                "start": new_start,
                "end": new_end,
                "capacity": args.capacity,
            }
        )
        save(args.state, state)
        print(f"added {args.id}")
    elif args.command == "remove-slot":
        slot = find_slot(state, args.id)
        slots.remove(slot)
        save(args.state, state)
        print(f"removed {args.id}")
    elif args.command == "book":
        slot = find_slot(state, args.slot)
        if len([b for b in bookings if b["slot"] == slot["id"]]) >= slot["capacity"]:
            fail(f"slot full: {slot['id']}", 1)
        booking_id = f"B{len(bookings) + 1}"
        bookings.append({"id": booking_id, "slot": slot["id"], "name": args.name})
        save(args.state, state)
        print(f"booked {booking_id}")
    elif args.command == "cancel":
        state["bookings"] = [b for b in bookings if b["id"] != args.booking]
        save(args.state, state)
        print(f"cancelled {args.booking}")
    elif args.command == "list":
        for s in sorted(slots, key=lambda s: (s["start"], s["id"])):
            taken = len([b for b in bookings if b["slot"] == s["id"]])
            print(f"{s['id']}\t{s['room']}\t{s['start']}\t{s['end']}\t{taken}/{s['capacity']}")
    elif args.command == "who":
        slot = find_slot(state, args.slot)
        for b in bookings:
            if b["slot"] == slot["id"]:
                print(b["name"])


if __name__ == "__main__":
    main()
