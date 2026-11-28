# Support ticket summary, last 90 days (Bexley Thorn)

| Theme | Tickets | Notes |
|---|---|---|
| Same order id entered twice | 7 | The second entry went in without complaint. Ask: adding an id that already exists should fail as a validation error (exit code 2) with a message on stderr containing `duplicate id`, and the store should be left unchanged. |
| Bad amounts | 4 | `--amount lots` and `--amount -5` were both stored. Ask: an amount that is not a number, or is negative, should fail as a validation error (exit code 2) with a message on stderr containing `invalid amount`. |
| "Which export file is the right one?" | 3 | See the finance interview. |
