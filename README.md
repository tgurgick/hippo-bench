# HIPPO-Bench

*Which words in a spec move the build, and which just win the meeting.*

A harness for measuring which spec formats, and which parts of a spec, actually improve
what a coding agent builds, especially when the ask from leadership is vague or wrong.
The design is in [SPEC.md](SPEC.md), the milestones in [PLAN.md](PLAN.md), and the
reasons behind design changes in [DECISIONS.md](DECISIONS.md).

## Status

Every milestone's code (M0–M11) is built and runs end to end **with the mock provider**:
scripted stand-ins for the models. No live model has rendered, written, judged or built
anything yet, and no paid run has been made. `CLAUDE.md` has the honest per-milestone
state, and `DECISIONS.md` lists what is waiting on a person (search for "your call").

What works today, at no cost:

- The clean condition: nine formats, the fidelity gate, two budget profiles, clarify
  mode, change requests, and grading with trajectory, churn, hygiene, drift and rubric.
- The HiPPO condition on the toy task's hand-written scenarios: the writer, the
  `no_spec` baseline, spec scoring, directive calibration and the authority dose.
- The ingredient track: tagging, ablated variants and the 32-run composed design.
- The analysis report, with each dev-cycle family reported on its own and no composite.

What a first live run still needs: an `ANTHROPIC_API_KEY`, your review of the five
hand-written tasks in `pilot_tasks/`, and (for HiPPO on those tasks) scenarios made by
a live degrader and approved by a person.

## Setup

```bash
uv sync
```

```bash
docker build -t hippo-bench/python:3.12-v1 docker/python
```

**macOS note.** If this repo lives in an iCloud-synced folder (Desktop or Documents),
macOS can flag the editable-install `.pth` file as hidden, and Python 3.12 then skips
it: `uv run hippo` fails at random with `No module named 'hippo'`. Install real files
instead by setting this in your shell before any `uv` command:

```bash
export UV_NO_EDITABLE=1
```

**If `docker build` hangs** at "load metadata", the Docker Desktop credential helper is
stuck. Pull the base image once with a config that has no `credsStore`, then build.

## Run

Unit tests (no Docker, no API calls; about 8 minutes):

```bash
uv run pytest
```

Integration tests (need Docker and the image above):

```bash
uv run pytest -m integration
```

### Mock experiments (free)

Each runs in Docker with scripted models and writes a report under
`artifacts/reports/<name>/main/` (`report.html`, `report.md`, `summary.md`,
`results.jsonl`, charts).

The smallest one, two formats on the toy task:

```bash
uv run hippo run experiments/toy.yaml
```

Every clean-condition feature on the toy task:

```bash
uv run hippo run experiments/toy-full.yaml
```

The HiPPO condition on the toy task's golden scenarios:

```bash
uv run hippo run experiments/toy-hippo.yaml
```

The ingredient track:

```bash
uv run hippo run experiments/toy-ingredients.yaml
```

A dress rehearsal of the pilot on the five tasks in `pilot_tasks/` (180 builds, about
15 minutes):

```bash
uv run hippo run experiments/pilot-mock.yaml
```

A second, independent pass of any experiment gets its own label:

```bash
uv run hippo run experiments/toy.yaml --pass-label pass2
```

Progress across an experiment's matrix:

```bash
uv run hippo status experiments/toy-full.yaml
```

### Live runs (paid; need `ANTHROPIC_API_KEY`)

Always print the estimate first. Every paid command takes `--estimate`, asks before
spending, and stops at the experiment's `max_cost_usd`.

One live build of the toy task (M1's exit check):

```bash
uv run hippo run experiments/toy-live.yaml --estimate
```

The clean pilot (M7) is three steps: a calibration pass, setting each task's tight
budget from it, then the pilot.

```bash
uv run hippo run experiments/calibration.yaml --estimate
```

```bash
uv run hippo calibrate experiments/pilot.yaml --from-experiment pilot-calibration
```

```bash
uv run hippo run experiments/pilot.yaml --estimate
```

The HiPPO pilot (`hippo-pilot.yaml`, `hippo-opinion.yaml`) and the ingredient run
(`ingredients-v1.yaml`) refuse to start until the pilot tasks have approved scenarios
and the config names a spec-score judge from a second provider (DECISIONS.md D-041).
Their `--estimate` says what is missing.

### Working with one stage

Build and grade one spec file by hand:

```bash
uv run hippo build tests/fixtures/toy_task/specs_golden/wrong_directive/good.md --task path:tests/fixtures/toy_task -c experiments/toy-live.yaml --estimate
```

Make a scenario for a task, then validate, review and approve it:

```bash
uv run hippo scenario --help
```

Ingest a task from a git repo (see `experiments/sources/example.yaml`), then extract
its facts and review them:

```bash
uv run hippo ingest repo experiments/sources/example.yaml
```

```bash
uv run hippo extract <task-id> -c experiments/extract.yaml --estimate
```

`hippo --help` lists the rest: `render`, `verify`, `obfuscate`, `probe`, `grade`,
`analyze`, `write`, `specscore`, `change`, `ingredients`.

Outputs land in `artifacts/`: `specs/`, `written_specs/`, `runs/` (transcript, usage,
workspace, host-side snapshot repo), `grades/`, `reports/<experiment>/<pass>/` and
`logs/` (including `spend.jsonl`, the spend ledger).

## Layout

| Path | What |
|---|---|
| `src/hippo/` | The harness. `pipeline/` runs experiments; one package per stage (`render`, `verify`, `builders`, `grade`, `analyze`, `degrade`, `write`, `specscore`, `ingredients`, `obfuscate`, `changes`, `stakeholder`, `extract`, `sources`); `commands/` holds one CLI subcommand per file |
| `formats/` | Format plugins: nine formats, the `freeform` writer control and `composed` |
| `pilot_tasks/` | Five original tasks, each with a reference, hidden tests, a scripted partial build and one change request |
| `scenarios/recipes/` | Ladder levels, stressors and the authority-dose template |
| `ingredients/taxonomy.yaml` | The 11 ingredients and their tagging rules |
| `experiments/` | Experiment configs, mock and live |
| `docker/` | The base Python image with a fixed offline wheelhouse, and the `claude_code` image (not yet built) |
| `tests/fixtures/toy_task/` | The toy task: goals, facts, interface, reference, hidden tests, golden scenarios, a change request and mock build scripts |
| `tasks/` | Tasks ingested from repos (gitignored) |
| `STANDARDS.md` | The checklist a review pass applies |
