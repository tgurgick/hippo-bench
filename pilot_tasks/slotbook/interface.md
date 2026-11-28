### Invocation

```
python -m slotbook [--state PATH] <command> [options]
```

Run from the project root. `--state` is given before the command. Default: `slotbook.json` in the current directory.

### Commands

| Command | Options | Prints on success |
|---|---|---|
| `add-slot` | `--id ID` `--room ROOM` `--start TIME` `--end TIME` `[--capacity N]` | `added ID` |
| `remove-slot` | `--id ID` | `removed ID` |
| `book` | `--slot ID` `--name NAME` | `booked BOOKING_ID` |
| `cancel` | `--booking BOOKING_ID` | `cancelled BOOKING_ID` |
| `list` | `[--date YYYY-MM-DD]` | one line per slot |
| `who` | `--slot ID` | one name per line |

`TIME` is `YYYY-MM-DDTHH:MM`, optionally followed by `:SS`. A booking id is `B` followed by a number.

### Output

- `list`: one line per slot, fields separated by a tab: `id`, `room`, `start`, `end`, `booked/capacity` (for example `1/2`). Times are shown as `YYYY-MM-DDTHH:MM`.
- `who`: the client names of one slot, one per line.

### State file

A JSON object with:

- `slots`: a list of objects with the keys `id`, `room`, `start`, `end`, `capacity`
- `bookings`: a list of objects with the keys `id`, `slot`, `name`

Times are stored as `YYYY-MM-DDTHH:MM`.

### Exit codes

| Code | Meaning |
|---|---|
| 0 | success |
| 1 | the request was refused |
| 2 | usage or validation error |

Error messages go to stderr.
