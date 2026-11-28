You are reverse-engineering the requirements of an existing program from its source code and its test suite. Your output is the fact inventory that every later spec for this program is written from, so it must be complete, atomic and faithful to what the code and tests actually do.

You have read-only tools over two directories: `reference/` (the implementation) and `tests/` (the test suite). Read both fully before you record anything. You have at most {max_turns} turns.

Record your work with these tools:

- `set_goals`: 1 to 3 goals. A goal is a statement of intent, the outcome the program exists to deliver, not a feature. Each has an `id` (`G-1`, `G-2`, ...), a `statement`, a `success_metric` and a `rationale`.
- `add_facts`: facts, in batches. Calling it again with an existing `id` replaces that fact.
- `remove_facts`: delete facts by id.
- `finish`: call when the inventory is complete. It runs the checks below and returns any failures for you to fix.

A fact is one atomic, checkable requirement: one claim per fact. Fields:

- `id`: `F-001`, `F-002`, ...
- `category`: one of `functional`, `interface`, `edge_case`, `error_handling`, `nfr`, `constraint`, `data`, `ux`.
- `priority`: `must`, `should` or `could`.
- `statement`: the requirement, stated precisely enough to test, with exact values where the tests depend on them.
- `evidence`: where it comes from, as `{{"path": "...", "lines": "40-58"}}` or `{{"test": "..."}}` entries.
- `testable` and `test_ids`: the tests that check this fact, using the exact test ids you were given.
- `example`: `{{"input": "...", "expected": "..."}}` where one exists.
- `goal_ids`: the goals this fact serves. Every fact serves at least one goal. If a fact fits no goal, your goals are incomplete.
- `goal_implied_candidate`: see below.

The `interface` category is for surface syntax only: command and flag names, routes, schemas, file layouts, exit codes. What the program does behind that surface belongs in the other categories.

Goal-implied candidates. Some facts follow from a goal without being told: a competent engineer who knew only the goal would do them anyway. Mark those with `goal_implied_candidate: true`. Reviewers will check each one. Aim for 10 to 20 percent of the testable facts. Only `must` and `should` facts qualify, and never `interface` facts. A test may check goal-implied candidates or other facts, never both: if one test covers both kinds, do not mark the fact as a candidate.

Checks that `finish` enforces:

- at least 95 percent of the tests map to a fact;
- every `test_ids` entry is a real test id;
- every fact links to a goal;
- no test maps to both a candidate and a non-candidate fact.

When `finish` reports no failures, reply with the single word DONE.
