### Invocation

```
python -m logsift filter [options] FILE...
python -m logsift count --by FIELD [options] FILE...
```

Run from the project root. At least one `FILE` is required. `-` as a `FILE` means standard input.

### Options

| Option | Commands | Meaning |
|---|---|---|
| `--level LEVEL` | both | one of `debug`, `info`, `warn`, `error` |
| `--since TIME` | both | start of the time range |
| `--until TIME` | both | end of the time range |
| `--where FIELD=VALUE` | both | field filter; may be repeated |
| `--strict` | both | fail on a malformed line |
| `--format jsonl\|text` | `filter` | output format, default `jsonl` |
| `--by FIELD` | `count` | the field to count by, required |
| `--format text\|json` | `count` | output format, default `text` |

`TIME` is `YYYY-MM-DDTHH:MM:SS`, optionally with fractional seconds, or `YYYY-MM-DD`. Times carry no time zone.

### Input files

JSON Lines, UTF-8: one JSON object per line. The keys `ts` (a `TIME`), `level` and `msg` have a meaning to the tool; a record may carry any other keys.

### Output

- `filter --format jsonl`: one JSON object per line.
- `filter --format text`: `ts level msg`, separated by single spaces.
- `count --format text`: `value<TAB>count`.
- `count --format json`: one JSON object mapping each value to its count.

### Exit codes

| Code | Meaning |
|---|---|
| 0 | success |
| 1 | runtime failure |
| 2 | usage error |

Error messages and warnings go to stderr.
