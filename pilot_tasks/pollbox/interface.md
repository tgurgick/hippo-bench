### Invocation

```
python -m pollbox tally --survey FILE [--format text|json] [--weighted] [--out FILE] [--rejects FILE] RESPONSES [RESPONSES ...]
```

Run from the project root. `--format` defaults to `text`. The report goes to stdout, or to the `--out` file when given.

### Survey file (`--survey`)

One JSON object:

```json
{
  "title": "Canteen survey",
  "questions": [
    {"id": "lunch", "type": "single", "text": "Do you eat lunch in the canteen?", "options": ["yes", "no", "sometimes"]},
    {"id": "dishes", "type": "multi", "text": "Which dishes would you like more often?", "options": ["soup", "salad", "curry", "pasta"], "max_choices": 2},
    {"id": "rating", "type": "scale", "text": "Rate the canteen.", "min": 1, "max": 5},
    {"id": "comment", "type": "text", "text": "Anything else?"}
  ]
}
```

- `type` is one of `single`, `multi`, `scale`, `text`.
- `single` and `multi` have `options`, a list of strings. `multi` may have `max_choices`.
- `scale` has integer `min` and `max`.
- `text` (the question wording) is optional on every question.

### Response files

CSV with a header row. Columns, in any order:

| Column | Content |
|---|---|
| `respondent_id` | text |
| `submitted_at` | `YYYY-MM-DDTHH:MM:SS` |
| `weight` | a number; used only with `--weighted` |
| one column per question, named by the question `id` | `single`: one option. `multi`: options separated by `;`. `scale`: a whole number. `text`: free text. Empty when skipped. |

### JSON report (`--format json`)

```json
{
  "survey": "Canteen survey",
  "weighted": false,
  "responses": {"read": 3, "counted": 3, "duplicates": 0, "rejected": 0},
  "questions": [
    {"id": "lunch", "type": "single", "answered": 3,
     "options": [{"option": "yes", "count": 2, "percent": 66.7}, {"option": "no", "count": 1, "percent": 33.3}, {"option": "sometimes", "count": 0, "percent": 0.0}]},
    {"id": "rating", "type": "scale", "answered": 3,
     "options": [{"option": "1", "count": 0, "percent": 0.0}, "..."], "mean": 3.67},
    {"id": "comment", "type": "text", "answered": 2}
  ]
}
```

- `single` and `multi` questions have the keys `id`, `type`, `answered`, `options`.
- `scale` questions have `id`, `type`, `answered`, `options`, `mean`. Their options are the scale points as strings; `mean` is a number or `null`.
- `text` questions have `id`, `type`, `answered`.

### Text report (`--format text`)

```
Canteen survey
responses: 3 read, 3 counted, 0 duplicates, 0 rejected

lunch (single) answered: 3
  yes<TAB>2<TAB>66.7%
  no<TAB>1<TAB>33.3%
  sometimes<TAB>0<TAB>0.0%

rating (scale) answered: 3
  1<TAB>0<TAB>0.0%
  ...
  mean<TAB>3.67

comment (text) answered: 2
```

- Line 1 is the survey title; line 2 the row totals.
- Each question is a block preceded by a blank line: a header line `<id> (<type>) answered: <n>`, then one line per option made of two spaces, the option, a tab, the count, a tab and the percentage with one decimal and a `%` sign.
- A `scale` block ends with `  mean<TAB><mean>`, the mean with two decimals, or `-` when there is none.
- With `--weighted`, `answered` and the counts are written with two decimals.

### Rejects file (`--rejects`)

CSV with the header `file,row,respondent_id,reason`. `file` is the response file as named on the command line; `row` is the number of the data row within that file, starting at 1 for the first row after the header. `reason` is one of `missing_id`, `bad_timestamp`, `bad_weight`, `bad_answer:<question id>`.

### Exit codes

| Code | Meaning |
|---|---|
| 0 | success |
| 1 | an input file cannot be used |
| 2 | usage error |

Error messages go to stderr.
