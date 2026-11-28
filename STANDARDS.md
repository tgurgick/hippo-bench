# STANDARDS.md — what every review pass checks

A review pass reads the current tree (and any open work branches) against this list and
reports findings as `file:line`, the standard broken, and the smallest fix. It reports
only what it can point to. "Looks fine" is a valid result.

Severity: **block** (fix before the next push), **fix** (fix this milestone), **note**.

## 1. Security and isolation (block)

1. **No secrets in the tree or in artifacts.** No API keys, tokens or `.env` content in
   source, tests, fixtures, configs, logs or stored transcripts. Keys are read from the
   environment only, at the provider-client edge.
2. **No API key reaches a builder container.** Not in its environment, its filesystem,
   its command line or a mounted file. `claude_code` talks only to the host-side proxy.
3. **Builders see only the toolchain and `/workspace/SPEC.md`.** No mount, copy or
   prompt carries `reference/`, `tests/`, `facts.jsonl`, `goals.json`, `manifest.json`,
   other runs, snapshots or this repo.
4. **Goal-implied facts never enter a spec input.** Every route to a renderer, writer,
   stakeholder agent, degrader bundle or ablated spec goes through a function that
   removes them, and a test asserts it.
5. **The writer sees only the bundle and the format plugin.** Never the manifest,
   facts, goals or tests. `write/system.md` is neutral and its hash is pinned by a test.
6. **Untrusted code runs only in the no-network sandbox.** Reference code, hidden
   tests and built workspaces never execute on the host outside unit-test doubles.
7. **No shell injection.** `subprocess` gets argument lists, not `shell=True` with
   interpolated values. Values placed in an in-container shell command are quoted with
   `shlex.quote`.
8. **Paths from models, configs and archives are confined.** Resolve, then check the
   result is inside the allowed root. Symlinks are not followed out of it.
9. **No unsafe deserialization.** `yaml.safe_load` only. No `pickle`, `eval` or `exec`
   on data. Model output is parsed as JSON and validated with pydantic.
10. **Network policy holds.** Build and grade containers run with no network (the
    `claude_code` builder reaches the proxy and nothing else).

## 2. Cost safety (block)

1. Every command that can make a paid call has `--estimate` and prints the estimate
   before a multi-call run.
2. Every paid loop checks the per-build budget and the experiment's `max_cost_usd`, and
   stops at the cap.
3. A model with no price on file cannot be called.
4. Model IDs are pinned. The string "latest" never appears in a config.

## 3. Measurement integrity (block)

1. **No composite score.** No code, table or chart sums, averages or ranks across
   conditions, tracks or dev-cycle families.
2. Must-fact pass rate excludes goal-implied facts. Rubric scores are reported apart
   from test scores. The `neither` directive outcome is never folded into another rate.
3. Authority-dose variants differ only in the speaker and force spans; the check is a
   hard failure.
4. Significance tests are suppressed, with a stated reason, below 10 tasks.
5. Swirl is computed only on cells with at least 5 seeds and shown beside pass rate.
6. Bundles and fixtures use fictional people and companies only.

## 4. Code quality (fix)

1. `ruff check` and `ruff format --check` are clean. `pytest` is green.
2. Everything is type-hinted. Public functions say what they return.
3. Modules stay small and single-purpose (a module past ~300 lines needs a reason).
   Plain functions, dataclasses and pydantic models; no class hierarchies.
4. No dead code: no unused functions, parameters, config fields, files or imports, and
   no commented-out code. A config field must be read somewhere.
5. No duplicated logic. One function owns each rule (fact scoring, spec inputs, cost).
6. Errors are specific and say what to do. No bare `except`, no swallowed exceptions.
7. Artifacts go through `store.py`. Prompts live in `*.md` beside the code that uses
   them and their hash is in the artifact key. Logs are JSON lines per stage.
8. Unit tests never call a live API or need Docker. Docker and API tests are marked
   `integration`. Each isolation rule in section 1 has a test.
9. Comments explain why, not what. Docstrings match what the code does now.

## 5. Dependencies (fix)

1. Runtime dependencies are only those CLAUDE.md lists. A new one needs the user's
   approval first.
2. Every dependency in `pyproject.toml` is imported by code under `src/`. One that is
   not gets removed.
3. The standard library is preferred when it does the job in a few lines.
4. Heavy imports (`pandas`, `scipy`, `statsmodels`, `matplotlib`, `docker`) are imported
   inside the modules that need them, so `hippo --help` stays fast.
5. The Docker wheelhouse is one fixed set for every task and hints at no task.

## 6. Direction of the build (note, or fix when it diverges)

1. The work matches `SPEC.md`. A divergence has a `DECISIONS.md` entry (date, issue,
   decision, rationale).
2. `CLAUDE.md` progress boxes are honest: a box is ticked only when its exit criterion
   was met, and a line says what is built but unverified.
3. Nothing is built that no milestone asks for.
4. `README.md` commands work as written.
5. Each stage is resumable: a re-run skips finished work.
