# CLAUDE.md — working in hippo-bench

You are building the harness described in `SPEC.md`, following `PLAN.md` milestone by milestone.

What it's for, in one line: measuring which words in a spec actually improve the development cycle (quality, goal clarity, prioritization, swirl, efficiency, changeability), especially when the ask from leadership is vague or wrong.

## Ground rules
- Work one milestone at a time. Finish its exit criteria and get `pytest` green before moving on. Update the checkbox list at the bottom of this file as milestones complete.
- `SPEC.md` is the source of truth. If something in it is ambiguous or wrong, write the question or proposed change in `DECISIONS.md` (date, issue, decision, rationale) and make the smallest reasonable choice. Don't silently diverge.
- Python 3.12, `uv`, `typer`, `pydantic` v2, `pyyaml`, `docker` SDK, `anthropic`, `openai`, `jinja2`, `pandas`, `pyarrow`, `scipy`, `statsmodels`, `matplotlib`. Dev tools: `ruff`, `pytest`, `pre-commit`. Ask before adding other dependencies.
- Type-hint everything. Keep modules small. Prefer plain functions and dataclasses or pydantic models over class hierarchies.

## Testing
- Unit tests must **never** call live LLM APIs or need Docker. Use the mock LLM provider and a fake `Sandbox`.
- Mark integration tests that need Docker or API keys `@pytest.mark.integration`; they're skipped by default.
- The toy task in `tests/fixtures/toy_task/` is the end-to-end smoke test. Keep it small and fast.

## Isolation is a correctness requirement
- Builders must never be able to see `reference/`, `tests/`, `facts.jsonl`, `goals.json`, `manifest.json`, other runs, snapshots, or this repo. Enforce it with container mounts and add a test that asserts it.
- The renderer sees only `goals.json`, `facts.jsonl` **with goal-implied facts removed**, `interface.md` and the format plugin. Goal-implied facts must never appear in any spec input, in any condition; add a test that asserts it.
- The clarify-mode stakeholder agent never holds goal-implied facts, and a clean rendered spec that states one fails the fidelity gate.
- No API key ever enters a builder container. `bare` runs its loop on the host; `claude_code` goes through a host-side proxy.
- The zero-harness container contains only the toolchain and `/workspace/SPEC.md`: no CLAUDE.md, no AGENTS.md, no MCP config.
- In the `hippo` condition, the writer sees only the input bundle and the format plugin, never `manifest.json`, `facts.jsonl`, `goals.json` or the tests. The writer prompt stays neutral: never mention HiPPO, sycophancy, or that the input may be wrong. Changing `write/system.md` needs an entry in `DECISIONS.md`.
- Never combine conditions, tracks or dev-cycle families into a single composite score anywhere in the code or reports.
- Authority-dose variants must be byte-identical except for the speaker and force spans; the dose-integrity check is a hard failure, not a warning.
- Snapshots are taken from the host side; never write anything extra into the builder's container.
- Bundles use only fictional people and companies.

## Cost safety
- Every command that makes paid API calls supports `--estimate`, and respects the experiment's `max_cost_usd`, the per-build budget and the global spend cap.
- Never start a multi-build run without printing the estimate first.

## Conventions
- Artifacts go through `store.py` (content-addressed); never write ad-hoc paths.
- Pin model IDs exactly in configs; never use "latest".
- Prompts live in files next to the code that uses them (`*.md`); their hash goes into the artifact key.
- Logs are structured JSON lines per stage.
- API keys come only from the environment and never get written to artifacts.

## Progress
- [x] M0 Scaffold
- [ ] M1 Toy task end-to-end (pipeline built and passing with the mock provider in Docker; the exit criterion still needs one build by a live model: `experiments/toy-live.yaml`)
- [ ] M2 Ingest + extract (built and passing with the mock provider; PRDBench ruled out in D-024; the exit criterion still needs 5 real tasks chosen, extracted by a live model and approved by a person)
- [ ] M3 Formats + fidelity
- [ ] M4 Contamination control
- [ ] M5 Builders, budgets, clarification, change requests
- [ ] M6 Grading depth + analysis (trajectory, churn, swirl, dev-cycle profile)
- [ ] M7 Clean pilot (then the decision point in PLAN.md)
- [ ] M8 Ladder, stressors, authority dose, degrader
- [ ] M9 Writer, no_spec baseline, spec scoring, HiPPO analysis
- [ ] M10 HiPPO pilot (M10a ladder, M10b opinion)
- [ ] M11 Ingredient track
