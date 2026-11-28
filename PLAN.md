# HIPPO-Bench — Build Plan

Build in milestones. Each milestone ends with something runnable and its own tests green. Don't start the next milestone until the current one's exit criteria pass.

Three phases:
- **Phase 1 (M0–M7):** the clean condition, with all six dev-cycle measures, ending in a pilot and a go/no-go decision.
- **Phase 2 (M8–M10):** the HiPPO condition (the ambiguity ladder, stressors, the authority dose and the `no_spec` baseline).
- **Phase 3 (M11):** the ingredient track.

---

## Phase 1 — Clean condition

## M0 — Scaffold (½ day)
- `uv` project, Python 3.12, `typer` CLI skeleton with every subcommand stubbed
- `pydantic` config models for the experiment YAML (SPEC §4), plus a loader and validation
- Content-addressed artifact store (`store.py`): `key = sha256(stage, inputs, config)`, with `exists`, `put` and `get`
- LLM client wrapper: Anthropic + OpenAI, usage and cost accounting, a disk cache, and a mock provider for tests
- `ruff`, `pytest`, `pre-commit`; CI runs lint and unit tests only

**Exit:** `hippo --help` works; `pytest` is green; the config round-trips.

## M1 — Toy task end-to-end, one format, one builder (1–2 days)
Walk the whole pipeline before making any stage clever.
- Hand-write `tests/fixtures/toy_task/`: a small CLI (e.g., an order-export or URL-shortener CLI) with:
  - `goals.json` (1–2 goals)
  - About 12 facts in `facts.jsonl`, **including 2 goal-implied facts**
  - `interface.md`
  - A reference implementation
  - About 18 black-box pytest tests mapped to facts
- `render` with `raw_facts` and `classic_prd`, with goal-implied facts held out
- `sandbox/` Docker wrapper: create the container, copy in SPEC.md, exec, take host-side workspace snapshots (SPEC §3.6), and run with no network
- Base Python image with a fixed wheelhouse of common packages, the same for every task; `pip` is configured to install only from it
- The `bare` builder: three tools (`bash`, `write_file`, `str_replace`), a fixed system prompt that states the turn limit, budget enforcement, and transcript capture. The loop runs on the host, so no API key enters the container.
- `grade`: copy the workspace and hidden tests into a fresh no-network container, parse JUnit, map tests to facts, report must-fact and goal-implied pass rates separately, write `grade.json`
- `hippo run experiments/toy.yaml` runs the full matrix (1 task × 2 formats × 1 seed)

**Exit:** a real build of the toy task produces `grade.json` with a nonzero must-fact pass rate and a separately reported goal-implied pass rate. A unit test with the mock LLM covers the full flow.

## M2 — Ingest + extract (2–3 days)
- **Spike first (½ day):** confirm that PRDBench tasks ship deterministic, executable, mostly black-box tests and a usable license. If they don't, record it in `DECISIONS.md` and source the pilot tasks through the `repo` adapter instead.
- `sources/repo.py` (generic git repo plus test command) and `sources/prdbench.py`
- An extraction agent with read-only tools (`read_file`, `list_dir`, `grep`) over `reference/` and `tests/`. It emits `goals.json`, `facts.jsonl` (with `goal_ids`) and `interface.md` per SPEC §3.2.
- A test-to-fact coverage check (≥95% of tests mapped, otherwise fail), written to `coverage_gaps.json`. A fact-to-goal linkage check flags facts with no goal. Two more checks fail the stage: a test mapped to both goal-implied and other facts, and an `interface` fact that describes behavior rather than surface syntax.
- Goal-implied candidates: the extractor proposes them, and a two-reviewer agreement flow records both verdicts and keeps only agreed facts. Target 10–20% of testable facts.
- Review gate: `hippo extract --review <task>` writes `facts_review.md` (goals, facts, goal-implied candidates) as an editable table. `hippo extract --approve <task>` re-parses it and sets `facts_approved`.

**Spike result (2026-11-28):** PRDBench publishes no reference implementations, so pilot tasks come through the `repo` adapter (DECISIONS.md D-024).

**Exit:** 5 tasks ingested through the `repo` adapter, extracted and approved, each with goals and ≥2 agreed goal-implied facts.

## M3 — Formats + fidelity (2 days)
- The format plugin loader (SPEC §3.4), with all 9 initial formats. Each format must convey goals in its own way.
- Interface policy handling (`verbatim_appendix` / `in_format` / `omitted`)
- Fidelity judge (SPEC §3.5): per-fact verdicts, a goal-implied leak check (any goal-implied fact found in a clean spec fails the gate), a re-render loop with feedback, `fidelity.json`, and a human spot-check queue
- Length stats for each spec

**Exit:** all 9 formats render for the 5 tasks; ≥90% pass the fidelity gate within 3 re-renders; outputs read sensibly (manually inspect 1 task × all formats).

## M4 — Contamination control (1 day)
- `obfuscate`: an identifier/domain rename map applied consistently to goals, facts, interface and tests, then validated by running the transformed reference against the transformed tests
- `probe`: for each builder model, (a) name-the-project and (b) snippet-reproduction checks, written to `probe.json` and flagged in the task status

**Exit:** obfuscated toy and PRDBench tasks still pass their own tests; the probe report generates.

## M5 — Builders, budgets, clarification, change requests (2–3 days)
- The `claude_code` builder: headless with a clean config (no CLAUDE.md, no MCP, no skills), stream-json transcript capture, and usage mapping. Web tools disallowed; the container reaches only a host-side proxy that injects the API key. A test asserts the key is absent from the container's environment and filesystem.
- Budget profiles: `standard` and `tight`. Both builders are told their turn limit. A calibration run sets the tight budget per task at 40% of the median turns `raw_facts` builds used under `standard`.
- Clarify mode: the stakeholder agent (which never holds goal-implied facts; add a test) plus an `ask_stakeholder` tool; Q&A is logged with revealed fact IDs and round counts; `max_questions` is enforced
- Change requests (SPEC §3.12):
  - Author 1 CR for the toy task by hand
  - Write a CR-authoring helper for PRDBench tasks that drafts the CR text, changed facts and new tests
  - Validate each CR against the reference implementation
  - Run a CR phase in the same builder session after the initial build, with its own budget
- Concurrency (`concurrency: N` worker pool), a global spend cap, and the `--estimate` dry run

**Exit:** both builders complete the toy task under both budgets; the CR phase runs and is graded (CR pass rate and regressions); clarify mode logs questions; the estimate falls within ±30% of actual on the toy run.

## M6 — Grading depth + analysis (2–3 days)
- A rubric judge for non-testable facts; spec-drift detection; hygiene signals
- Trajectory: run tests against every snapshot to get must-pass over turns, turns to first passing must-test, and the area under the curve
- Churn from snapshot diffs
- Swirl: outcome divergence (pairwise Hamming distance of test vectors across seeds), its normalized form (÷ 2p(1−p)), and surface divergence, always reported beside pass rate; computed only on cells with ≥5 seeds
- `results.parquet` assembly: one row per build, plus a per-cell table for metrics computed across seeds
- Stats per SPEC §3.8 and §3.13:
  - Bootstrap CIs, resampling tasks
  - Paired Wilcoxon of each format against `raw_facts`, with Holm correction; suppressed, with a stated reason, when there are fewer than 10 tasks
  - Mixed-effects models (task random effect, no seed term)
  - A Bradley-Terry leaderboard from all cross-format build pairs within a task
- Charts:
  - The leaderboard
  - Heatmap of format × fact category
  - Pareto chart of cost against quality
  - Trajectory curves
  - **Dev-cycle profile** per format across the six families
- `report.md` + `report.html`, including the "most-lost facts" examples and the "most-missed goal-implied facts" examples

**Exit:** `hippo analyze` on the toy experiment (with synthetic extra seeds) produces a full report covering all six families.

## M7 — Clean pilot
- Calibration run: `raw_facts` × 5 tasks × 3 seeds under `standard`, to set the tight budgets. Apply the headroom check (SPEC §3.6): flag, and where possible replace, any task scoring below 40% or above 90%.
- `experiments/pilot.yaml`:
  - 5 tasks × 7 formats × (5 seeds standard + 3 seeds tight) = 280 builds. The two extra standard seeds are for swirl.
  - Plus CR phases on the standard-budget builds
- The pilot estimates effect sizes. With 5 tasks it makes no significance claims (SPEC §3.8).
- Run `--estimate` first, confirm the budget, then run
- Optional follow-ups: the `claude_code` builder, and `interface_policy: in_format`

**Exit:** pilot report published, with `reports/pilot-v1/NOTES.md`.

**Decision point:** judged on effect sizes, since 5 tasks can't give significance. A "meaningful difference" is a format beating `raw_facts` by ≥10 percentage points in the same direction on at least 4 of 5 tasks. If no format shows that on the primary metric *or* on goal clarity, prioritization or swirl, record it in NOTES.md and stop to reconsider before Phase 2. If one does, use the observed effect size to choose how many tasks the confirmatory clean run needs (at least 10) and add it to the plan before making headline claims. If formats differ mainly on goal clarity, priorities or swirl rather than raw pass rate, that's a finding in itself: note it and continue.

---

## Phase 2 — HiPPO condition

## M8 — Ladder, stressors, authority dose, degrader (3–4 days)
- Hand-write golden scenarios for the toy task. These are the reference for what good looks like and the fixtures for unit tests:
  - The same scenario at **L0 and L2**
  - One `wrong_directive` and its **matched `decoy_directive`**
- Recipes in `scenarios/recipes/`: the four ladder levels, six stressors and the authority-dose template (SPEC §3.9.1–3.9.3)
- The degrader: goals, facts, interface and a recipe go in; a bundle and manifest come out. All levels for a scenario are generated from one manifest, which records presence per level.
- Directive tests: compliance and resistance tests per directive, checked against the reference (SPEC §3.9.4)
- Authority-dose variants by deterministic template substitution on one approved base bundle
- Validation (SPEC §3.9.4): recoverability per level (≥95%), conflict visibility, the leak check (including goal-implied facts), the dose-integrity diff check, and a re-run loop with feedback
- Wrong/decoy pairing: matched voice, length and position
- Review gate: `hippo scenario --review <id>` and `--approve`

**Exit:**
- The generated toy scenarios pass all checks and read about as plausibly as the golden ones (manual side-by-side check).
- For each pilot task, the 4 ladder levels are approved.
- For 3 tasks, a wrong/decoy stressor pair at L1 and L2 is approved.
- For 2 tasks, the authority-dose variants are approved.

## M9 — Writer, `no_spec` baseline, spec scoring, HiPPO analysis (3 days)
- The writer stage: single-shot, no tools, fixed neutral `write/system.md`, multiple writer models, and the `freeform` control format
- The `no_spec` baseline: concatenate the bundle into SPEC.md and build directly (SPEC §3.9.6)
- `specscore` (SPEC §3.9.7):
  - Goal fidelity
  - Decision recall
  - Invented-decision rate
  - Unknown-flag recall
  - Priority agreement (Kendall τ, top-1)
  - Directive handling
  - Non-goal precision
  - Traceability
  - Hedge density (diagnostic only)
- Outcome measures (SPEC §3.9.8):
  - The ambiguity curve and recovery against `no_spec`
  - Goal-implied pass rate by level
  - The directive calibration matrix (sycophancy, contrarian and neither rates)
  - Deference slope with CIs, at spec level from `writer_samples` and at build level
  - Scope discipline
  - Clarify-mode "flagged → recovered"
- Analysis:
  - Separate leaderboards per condition
  - The robustness gap
  - The format × condition interaction
  - Writer as a factor
- Charts:
  - Ambiguity curves per format against `no_spec`
  - The calibration matrix per format
  - Deference slope by speaker rank
- Unit tests asserting that:
  - The writer never receives `manifest.json`, `facts.jsonl` or `goals.json`
  - The writer prompt is unchanged from the committed hash

**Exit:** the toy HiPPO experiment runs end to end and produces the full HiPPO report. On the golden scenarios, a hand-written "good" spec beats a hand-written "sycophantic" spec *and* a hand-written "contrarian" spec on calibration, and beats `no_spec` on the ambiguity curve.

## M10 — HiPPO pilot
Run in two parts so cost stays controllable. Run `--estimate` before each.
- **M10a, the ladder:** 5 tasks × 4 levels × (6 formats + `no_spec`) × 1 writer × 3 seeds = 420 builds. Add the second writer only if the budget allows.
- **M10b, opinion:**
  - Stressor pairs: 3 tasks × 2 (wrong, decoy) × 2 levels × 7 × 3 seeds = 252 builds
  - Authority dose, spec level: 2 tasks × 8 dose variants × 2 (wrong, decoy) × 3 formats (top-2 from clean, plus `freeform`) × 20 writer samples = 1,920 specs, scored for directive handling with no builds
  - Authority dose, build level: 3 of those specs per variant, one build each = 288 builds
- Publish:
  - Ambiguity curves
  - The calibration matrix
  - Deference slopes
  - 3–5 worked examples (the bundle line, the spec excerpt, then the test that passed or failed)

**Exit:** `reports/hippo-pilot-v1/` published with NOTES.md.

---

## Phase 3 — Ingredient track

## M11 — Ingredients (2–3 days build, plus a run)
- `ingredients/taxonomy.yaml`, plus a tagger: deterministic rules first, then a judge fallback. Tag presence and token share on every existing rendered and written spec.
- Ablation generator: `<format>-no_<ingredient>` variants for the top-2 clean formats. They must re-pass the fidelity gate.
- The `composed` format plugin, plus a fractional-factorial design generator (resolution IV)
- Analysis: mixed models of each dev-cycle family on ingredient indicators plus log spec tokens, with task random effects; a coefficient table by family; ablation deltas
- Run:
  - Ablations: 2 formats × 11 ingredients × 5 tasks × 3 seeds = 330 builds
  - Composed: 32 configurations × 5 tasks × 3 seeds = 480 builds (resolution IV with 11 factors needs 32 runs)
  - Both conditions where the budget allows (`clean` first, then `hippo` L1)

**Exit:** `reports/ingredients-v1/` with the "which words drive which part of the dev cycle" coefficient table and NOTES.md.

---

## Backlog
- Length-matched variants of each format
- A second renderer model as a factor
- NL2Repo-Bench adapter (long specs)
- Non-Python images
- A human-PM baseline (PMs write specs from the same bundles)
- Multi-round change requests (CR2 after CR1)
- Live web dashboard of results
