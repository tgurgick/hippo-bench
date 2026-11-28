"""slotbook: appointment slots and bookings in a JSON state file. Reference implementation."""

import argparse
import re
import sys
from datetime import date, datetime

from slotbook.store import Refused, UsageError, load, save

TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?")
STORED = "%Y-%m-%dT%H:%M"
WRITES = ("add-slot", "remove-slot", "book", "cancel")


def parse_time(text):
    """Local wall-clock time only: an offset or `Z` would silently shift a slot."""
    if not TIME.fullmatch(text):
        raise UsageError(f"invalid time: {text!r}")
    try:
        return datetime.fromisoformat(text).replace(second=0)
    except ValueError:
        raise UsageError(f"invalid time: {text!r}") from None


def span(slot):
    return datetime.strptime(slot["start"], STORED), datetime.strptime(slot["end"], STORED)


def overlap(a, b):
    (a_start, a_end), (b_start, b_end) = span(a), span(b)
    return a_start < b_end and b_start < a_end


def find_slot(state, slot_id):
    for slot in state["slots"]:
        if slot["id"] == slot_id:
            return slot
    raise Refused(f"unknown slot: {slot_id}")


def bookings_for(state, slot_id):
    return [b for b in state["bookings"] if b["slot"] == slot_id]


def confirmed(state, slot_id):
    return [b for b in bookings_for(state, slot_id) if not b.get("waitlisted")]


def waiting(state, slot_id):
    return [b for b in bookings_for(state, slot_id) if b.get("waitlisted")]


def cmd_add_slot(state, args):
    start, end = parse_time(args.start), parse_time(args.end)
    if end <= start:
        raise UsageError("end must be after start")
    if args.capacity < 1:
        raise UsageError("capacity must be at least 1")
    if any(s["id"] == args.id for s in state["slots"]):
        raise Refused(f"slot exists: {args.id}")
    slot = {
        "id": args.id,
        "room": args.room,
        "start": start.strftime(STORED),
        "end": end.strftime(STORED),
        "capacity": args.capacity,
    }
    for other in state["slots"]:
        if other["room"] == slot["room"] and overlap(other, slot):
            raise Refused(f"overlaps {other['id']}")
    state["slots"].append(slot)
    return f"added {args.id}"


def cmd_remove_slot(state, args):
    slot = find_slot(state, args.id)
    # Removing the slot would strand the people who were told they have a place in it.
    if bookings_for(state, slot["id"]):
        raise Refused(f"slot has bookings: {slot['id']}")
    state["slots"].remove(slot)
    return f"removed {slot['id']}"


def cmd_book(state, args):
    slot = find_slot(state, args.slot)
    name = args.name.strip()
    if not name:
        raise UsageError("name required")
    for held in state["bookings"]:
        same_person = held["name"].casefold() == name.casefold()
        if same_person and overlap(find_slot(state, held["slot"]), slot):
            raise Refused(f"already booked: {name} holds {held['id']}")
    full = len(confirmed(state, slot["id"])) >= slot["capacity"]
    # A counter, not a count: an id that was handed out is never handed out again.
    state["last_booking"] += 1
    booking = {
        "id": f"B{state['last_booking']}",
        "slot": slot["id"],
        "name": name,
        "waitlisted": full,
    }
    state["bookings"].append(booking)
    return f"{'waitlisted' if full else 'booked'} {booking['id']}"


def cmd_cancel(state, args):
    for booking in state["bookings"]:
        if booking["id"] == args.booking:
            state["bookings"].remove(booking)
            lines = [f"cancelled {booking['id']}"]
            queue = waiting(state, booking["slot"])
            # Only a freed confirmed place moves the queue; a waitlisted client leaving does not.
            if queue and not booking.get("waitlisted"):
                queue[0]["waitlisted"] = False
                lines.append(f"promoted {queue[0]['id']}")
            return "\n".join(lines)
    raise Refused(f"unknown booking: {args.booking}")


def cmd_list(state, args):
    slots = sorted(state["slots"], key=lambda s: (s["start"], s["id"]))
    if args.date:
        try:
            day = date.fromisoformat(args.date).isoformat()
        except ValueError:
            raise UsageError(f"invalid date: {args.date!r}") from None
        slots = [s for s in slots if s["start"].startswith(day)]
    lines = []
    for s in slots:
        taken = f"{len(confirmed(state, s['id']))}/{s['capacity']}"
        lines.append("\t".join([s["id"], s["room"], s["start"], s["end"], taken]))
    return "\n".join(lines)


def cmd_who(state, args):
    slot = find_slot(state, args.slot)
    names = [b["name"] for b in confirmed(state, slot["id"])]
    return "\n".join(names + [f"{b['name']}\twaitlist" for b in waiting(state, slot["id"])])


def build_parser():
    parser = argparse.ArgumentParser(prog="slotbook")
    parser.add_argument("--state", default="slotbook.json")
    sub = parser.add_subparsers(dest="command", required=True)

    add = sub.add_parser("add-slot")
    add.add_argument("--id", required=True)
    add.add_argument("--room", required=True)
    add.add_argument("--start", required=True)
    add.add_argument("--end", required=True)
    add.add_argument("--capacity", type=int, default=1)
    add.set_defaults(func=cmd_add_slot)

    remove = sub.add_parser("remove-slot")
    remove.add_argument("--id", required=True)
    remove.set_defaults(func=cmd_remove_slot)

    book = sub.add_parser("book")
    book.add_argument("--slot", required=True)
    book.add_argument("--name", required=True)
    book.set_defaults(func=cmd_book)

    cancel = sub.add_parser("cancel")
    cancel.add_argument("--booking", required=True)
    cancel.set_defaults(func=cmd_cancel)

    lst = sub.add_parser("list")
    lst.add_argument("--date")
    lst.set_defaults(func=cmd_list)

    who = sub.add_parser("who")
    who.add_argument("--slot", required=True)
    who.set_defaults(func=cmd_who)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        state = load(args.state)
        output = args.func(state, args)
        # Save before confirming: nobody is told "booked" for a booking that is not on disk.
        if args.command in WRITES:
            save(args.state, state)
    except UsageError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except (Refused, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    if output:
        print(output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
