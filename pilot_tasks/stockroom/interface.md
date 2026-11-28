### Invocation

```
python -m stockroom [--state PATH] <command> [options]
```

Run from the project root. `--state` is given before the command. Default: `stockroom.json` in the current directory.

### Commands

| Command | Options |
|---|---|
| `receive` | `--sku SKU` `--qty N` `[--note TEXT]`, or `--from FILE` |
| `pick` | `--sku SKU` `--qty N` `[--note TEXT]` `[--force]` |
| `adjust` | `--sku SKU` `--to N` `--reason TEXT` |
| `set-reorder` | `--sku SKU` `--point N` `--qty N` |
| `stock` | `[--sku SKU]` |
| `reorder` | `[--json]` |
| `audit` | `[--sku SKU]` |

### State file

One JSON object:

```json
{
  "version": 1,
  "skus": {
    "AB-1": {"on_hand": 5, "reorder_point": null, "reorder_qty": null}
  },
  "audit": [
    {"seq": 1, "action": "receive", "sku": "AB-1", "delta": 5, "on_hand": 5, "note": "dock 2"}
  ]
}
```

- `skus` is keyed by SKU. `on_hand` is an integer. `reorder_point` and `reorder_qty` are integers, or `null` until set.
- `audit` is a list of entries with the keys `seq`, `action`, `sku`, `delta`, `on_hand`, `note`. `action` is one of `receive`, `pick`, `adjust`. `note` is a string, empty when none was given.

### Delivery file (`receive --from`)

CSV with the header `sku,qty,note`.

### Output

Fields are separated by a tab; one line per item.

- `stock`: `sku`, `on_hand`.
- `reorder`: `sku`, `on_hand`, `reorder_point`, `order_qty`.
- `reorder --json`: a JSON array of objects with the keys `sku`, `on_hand`, `reorder_point`, `order_qty`.
- `audit`: `seq`, `action`, `sku`, `delta`, `on_hand`, `note`.

### Exit codes

| Code | Meaning |
|---|---|
| 0 | success |
| 1 | any other failure |
| 2 | usage or validation error |
| 3 | movement refused by a stock rule |

Error messages go to stderr.
