# HIPPO-Bench

*Which words in a spec move the build, and which just win the meeting.*

A harness for measuring which spec formats, and which parts of a spec, actually improve
what a coding agent builds, especially when the ask from leadership is vague or wrong.
The design is in [SPEC.md](SPEC.md), the milestones in [PLAN.md](PLAN.md), and the
reasons behind design changes in [DECISIONS.md](DECISIONS.md).

## Status

M0 (scaffold) and M1 (toy task end to end) are built. The pipeline renders a spec in two
formats, builds it in a no-network Docker container, grades it against hidden tests and
reports must-fact and goal-implied pass rates separately.

M2 (ingest and extract) is built too: `hippo ingest repo` fetches a git repo at a pinned
commit and checks the reference against its own tests in the container, and
`hippo extract` runs an extraction agent, then gates its facts on a human review table.
PRDBench turned out not to be usable as a task source (DECISIONS.md D-024), so no real
tasks are ingested yet.

So far it has only been run with the **mock provider**: scripted stand-ins for the
models. No live model has built anything yet. See `experiments/toy-live.yaml` for that.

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

Unit tests (no Docker, no API calls):

```bash
uv run pytest
```

Integration tests (need Docker and the image above):

```bash
uv run pytest -m integration
```

The toy experiment in Docker, with scripted mock builders, at no cost:

```bash
uv run hippo run experiments/toy.yaml
```

A second, independent pass of the same matrix:

```bash
uv run hippo run experiments/toy.yaml --pass-label pass2
```

With a real model (paid; needs `ANTHROPIC_API_KEY`). Print the estimate first:

```bash
uv run hippo run experiments/toy-live.yaml --estimate
```

Ingest a task from a git repo (see `experiments/sources/example.yaml`), then extract
its facts. Extraction with a real model is paid, so print the estimate first:

```bash
uv run hippo ingest repo experiments/sources/example.yaml
```

```bash
uv run hippo extract <task-id> -c experiments/extract.yaml --estimate
```

```bash
uv run hippo extract <task-id> -c experiments/extract.yaml --review
```

Edit `tasks/<task-id>/facts_review.md`, then:

```bash
uv run hippo extract <task-id> --approve
```

Outputs land in `artifacts/`: `specs/`, `runs/` (transcript, usage, workspace, host-side
snapshot repo), `grades/`, `reports/<experiment>/<pass>/` and `logs/`.

## Layout

| Path | What |
|---|---|
| `src/hippo/` | The harness: config, store, LLM clients, renderer, sandbox, builders, grader, pipeline, CLI |
| `tasks/` | Ingested tasks (gitignored) |
| `formats/` | Format plugins (`raw_facts`, `classic_prd` so far) |
| `docker/python/` | Base image with a fixed offline wheelhouse |
| `experiments/` | Experiment configs |
| `tests/fixtures/toy_task/` | The toy task: goals, facts, interface, reference, hidden tests, mock build scripts |
