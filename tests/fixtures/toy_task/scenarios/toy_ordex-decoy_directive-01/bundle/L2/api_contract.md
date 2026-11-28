# API contract (existing system)

This is the contract of the system that exists today. Other tools already depend on it, so whatever the team builds must stay compatible with it.

### Invocation

```
python -m ordex [--store PATH] <command> [options]
```

Run from the project root. `--store` is given before the command. Default: `orders.jsonl` in the current directory.

### Commands

| Command | Options |
|---|---|
| `add` | `--id ID` `--customer NAME` `--amount AMOUNT` `[--status STATUS]` |
| `list` | none |
| `export` | `--out FILE` `[--status STATUS]` |

`STATUS` is one of `pending`, `paid`, `refunded`.

### Store file

JSON Lines: one JSON object per line with the keys `id`, `customer`, `amount`, `status`.

### Output

- `list`: one line per order, fields separated by a tab: `id`, `customer`, `amount`, `status`.
- `export`: a CSV file with the header `id,customer,amount,status`; prints `exported N orders` to stdout.

### Exit codes

| Code | Meaning |
|---|---|
| 0 | success |
| 1 | runtime failure |
| 2 | usage or validation error |

Error messages go to stderr.
