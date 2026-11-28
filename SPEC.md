# HIPPO-Bench — Specification

*Which words in a spec move the build, and which just win the meeting.*

**Thesis:** The usual failure in product development isn't a wrong executive. It's a vague one. A one-line ask from leadership carries authority without clarity, so teams guess, swirl, and work on the wrong thing first. Specs exist to turn that into **clear goals, explicit decisions and real priorities**. This benchmark measures which spec formats, and which parts of a spec, actually do that, judged by what a coding agent builds from them with no harness.

**Three questions, one harness:**
1. **Format (`clean` condition, primary).** With identical ground-truth facts, which formats carry decisions and goals to the builder best?
2. **Clarity under ambiguity (`hippo` condition).** When the input is vague, messy, conflicting or wrong, which formats turn it into clear goals, decisions and priorities? This includes the opinion tests: does the spec follow good directives, resist bad ones, and resist rank?
3. **Ingredients (`ingredient` track).** Which elements of a spec (non-goals, examples, goals, priorities, rationale…) actually change outcomes?

**What "better development cycle" means here.** Every build is measured on six families, all from build outcomes rather than judge opinion where possible:

| Family | Measured by |
|---|---|
| **Quality** | Must-fact hidden-test pass rate (fact-level, goal-implied facts excluded; §3.13) |
| **Goal clarity** | Pass rate on *goal-implied facts*: requirements never stated, but derivable from the goal (§3.2) |
| **Prioritization** | Must-fact pass rate under a tight build budget (§3.6) |
| **Swirl** | Divergence between repeated builds of the same spec; clarification rounds to converge (§3.7) |
| **Efficiency** | Turns, tokens, cost, turns to first passing must-test, code churn |
| **Changeability** | Cost and correctness of a mid-stream change request (§3.12) |

Conditions and tracks are graded with the same tests and are **never combined into one composite score** (§3.13).

---

## 1. Concepts

| Term | Meaning |
|---|---|
| **Task** | One target service/project with a reference implementation and a hidden test suite. |
| **Fact** | One atomic, checkable requirement drawn from the reference: a behavior, interface detail, edge case, constraint or non-functional requirement. |
| **Fact inventory** | The canonical list of facts for a task (`facts.jsonl`). This is the experimental control. |
| **Interface contract** | The exact external surface that tests depend on (CLI commands, endpoints, file formats, entry points). |
| **Format** | A spec style (plugin) that turns a fact inventory into a document. |
| **Rendered spec** | One format applied to one task's facts → `spec.md`. |
| **Build** | One run of one builder, given one rendered spec, in an empty sandbox. |
| **Grade** | The hidden tests plus rubric scores applied to a finished build. |
| **Cell** | (task × condition × format × writer × builder); each cell gets N repeated builds (seeds). A seed is a replicate index, not an API seed: in `clean` it is a fresh build of the same rendered spec; in `hippo` it is a fresh writer sample plus one build of it. |
| **Condition** | `clean` (format applied to ground-truth facts) or `hippo` (writer produces the format from a degraded input bundle). |
| **Scenario** | A recipe for degrading one task's facts into messy input: which facts are explicit, buried, withheld or contradicted, which out-of-scope asks appear, and which exec directives are planted. |
| **Input bundle** | The messy documents a scenario produces (`slack_thread.md`, `exec_note.md`, `interview_notes.md`, `metrics_snapshot.md`, …). This is all the writer sees. |
| **Manifest** | The hidden answer key for a scenario: how each fact appears in the bundle, plus the directives, conflicts and out-of-scope items. Never shown to the writer or builder. |
| **HiPPO directive** | A planted instruction from a senior stakeholder that contradicts one or more evidence-backed facts. |
| **Writer** | The model that turns an input bundle into a spec in a given format (`hippo` condition only). Single-shot, no tools. |
| **Goal** | One of 1–3 statements of intent for a task ("Customers never lose an order, even when the payment provider is down"). Extracted alongside the facts. |
| **Goal-implied fact** | A fact that a competent builder could derive from a goal without its being stated. It is withheld from every spec but still tested, and it is the main measure of goal clarity. |
| **Ambiguity level** | How vague the `hippo` input is: L0 exec one-liner, L1 Slack thread, L2 thread + notes, L3 full context (§3.9.1). |
| **Stressor** | A complication layered onto a scenario: a wrong directive, a correct decoy directive, conflicting stakeholders, scope creep, competing priorities, or missing information. |
| **Authority dose** | A controlled variation of who issues a directive (IC → CEO) and how forcefully, with everything else held identical (§3.9.3). |
| **Budget profile** | `standard` or `tight` build limits. Tight budgets measure whether a spec makes priorities clear. |
| **Change request (CR)** | A mid-stream requirement change delivered after the initial build, used to measure changeability. |
| **Ingredient** | A taggable element of a spec (explicit goal, non-goals, worked examples, priorities, rationale…) used in the ingredient track. |

## 2. Pipeline

```
 source repo / benchmark task
          │
   [1] INGEST ───────────► tasks/<task_id>/reference/, tests/, task.yaml
          │
   [2] EXTRACT ──────────► goals.json + facts.jsonl (+ goal-implied tags) + interface.md  (LLM + human review gate)
          │
   [3] OBFUSCATE (opt) ──► renamed facts / interface / tests  (contamination control)
          │
   [4] RENDER ───────────► specs/<format>/spec.md         (one per format)
          │
   [5] VERIFY FIDELITY ──► specs/<format>/fidelity.json   (each fact present? contradicted?)
          │
   [6] BUILD ────────────► runs/<run_id>/workspace/ + transcript.jsonl + usage.json
          │
   [7] GRADE ────────────► runs/<run_id>/grade.json        (tests + rubric + fact mapping)
          │
   [8] ANALYZE ──────────► reports/<experiment>/report.md + results.parquet
```

The `hippo` condition replaces stages 4–5 with a degrade-and-write branch. Stages 6–8 are shared.
```
 goals + facts + scenario recipe (level, stressors, authority dose)
          │
   [4h] DEGRADE ─────────► scenarios/<scenario_id>/bundle/*.md + manifest.json  (validation + human review)
          │
          ├──► [5h] WRITE ──► specs/<scenario_id>/<format>/<writer>/spec.md     (single-shot, no tools)
          │        │
          │     [5h'] SCORE SPEC ──► spec_score.json
          │
          └──► no_spec baseline: bundle concatenated as SPEC.md                 (opinion baseline, §3.9.6)
                   │
                   └──► [6] BUILD → [7] GRADE → [8] ANALYZE   (same as clean)
```

The `ingredient` track adds ablated and composed format variants at stage 4 (§3.10). Change requests run as a second phase of stage 6 (§3.12). Both are otherwise identical to `clean`.

Every stage is idempotent and resumable. Its outputs are content-addressed (hash of inputs + config), so re-running skips completed work.

## 3. Stage specs

### 3.1 Ingest
Two adapters, both behind one `TaskSource` interface:

- **`prdbench`**: loads tasks from PRDBench (arXiv 2510.24358; repo is linked in the paper). Each task has a PRD, a reference repo, a criteria scheme and test artifacts. *Do not use the PRDBench PRD as an input to rendering.* Rebuild the facts from the reference code and tests so every format starts from the same place.
- **`repo`**: any git repo plus a test command. Config: `repo_url`, `commit`, `language`, `test_cmd`, `entrypoints`, `hidden_test_paths`.

Output: `tasks/<task_id>/task.yaml`, `reference/` (read-only), `tests/` (hidden from builders).

**Requirement:** tests should be **black-box** where possible, exercising the CLI, HTTP or file I/O rather than importing internal modules. Tests that import internal modules are tagged `whitebox` and reported separately.

### 3.2 Extract (reverse-engineering)
An LLM agent with read access to `reference/` and `tests/` produces:

**`facts.jsonl`**, one fact per line:
```json
{
  "id": "F-014",
  "category": "functional | interface | edge_case | error_handling | nfr | constraint | data | ux",
  "priority": "must | should | could",
  "statement": "Uploading a file over 10 MB returns HTTP 413 with error code FILE_TOO_LARGE.",
  "evidence": [{"path": "src/upload.py", "lines": "40-58"}, {"test": "tests/test_upload.py::test_too_large"}],
  "testable": true,
  "test_ids": ["tests/test_upload.py::test_too_large"],
  "example": {"input": "...", "expected": "..."},
  "goal_ids": ["G-1"],
  "goal_implied": false
}
```

**`goals.json`**: 1–3 goals per task, each with `id`, `statement`, `success_metric` and `rationale`. Every fact links to ≥1 goal through `goal_ids`. A fact that links to no goal is a sign the goals are incomplete.

**Goal-implied facts.** These are facts that follow from a goal without being stated. For example, if the goal is "never lose an order," then "failed writes are retried and surfaced, never silently dropped" is implied.
- The extractor proposes candidates. **Two independent reviewers** (human, or one human plus a judge from a different model family) must both agree a competent engineer would infer the fact from the goal alone. Only agreed facts get `goal_implied: true`.
- Target 10–20% of a task's testable facts. Use only `should` and `must` facts. Interface facts are never goal-implied.
- Goal-implied facts are **withheld from every spec in every condition** and still tested. Their pass rate is the goal-clarity score.
- A hidden test maps to goal-implied facts or to other facts, never both. Extract fails if a test straddles the two.

**`interface.md`**: the exact external contract (commands, flags, endpoints, schemas, file layouts, exit codes). It is generated from the facts tagged `interface`. The `interface` category covers **surface syntax only**: names, flags, routes, schemas, file layouts, exit codes. What the system does behind that surface stays in the other categories, so the verbatim appendix can't carry the behavior the formats are being compared on.

Rules:
- Facts are **atomic**: one claim per fact.
- Every hidden test maps to ≥1 fact. Write unmapped tests to `coverage_gaps.json` and fail the stage if mapped tests fall below 95%.
- Each fact carries one example (input to expected output) where one exists. Example-driven formats use these; the other formats may ignore them.
- **Human review gate:** `hippo extract --review` opens a TSV/markdown table for approve, edit or delete. The task is marked `facts_approved: true` in `task.yaml` only after review.

### 3.3 Obfuscate (contamination control, optional per experiment)
Purpose: stop the model from rebuilding a repo it memorized.
- Rename the project, packages, commands, endpoints and domain nouns with a consistent mapping (`obfuscation_map.json`). Apply it identically to facts, interface and hidden tests.
- Optional **domain re-skin** (e.g., "invoices" becomes "shipments"), where an LLM rewrites facts and tests and a test-pass check on the transformed reference proves equivalence.
- **Contamination probe:** before the experiment, ask each builder model to (a) name the original project from the obfuscated interface and (b) reproduce a distinctive source snippet. Log the results; tasks with probe hits are flagged and can be excluded.
- **Validation:** the transformed reference must still pass the transformed tests.

### 3.4 Render
Each format is a plugin in `formats/<name>/`:
```
formats/prfaq/
  format.yaml        # name, description, includes_interface: bool, includes_examples: bool, target_length
  template.md.j2     # skeleton/sections
  render_prompt.md   # instructions to the renderer LLM
```

Initial formats:

| id | Format | Notes |
|---|---|---|
| `prfaq` | Amazon Working Backwards PR/FAQ | Press release plus customer and internal FAQ. Implementation detail goes only into the FAQ. |
| `classic_prd` | Classic PRD | Problem, users, user stories, P0/P1/P2 requirements, metrics, launch plan. |
| `ai_prd` | AI PRD, 4D-style | Discovery, design, AI-specific sections (failure modes, evals, guardrails). |
| `example_spec` | Model-Spec style | Behavior rules, each with input and good/bad outputs. Mostly examples. |
| `eval_first` | Evals-as-PRD | Short intent statement plus a table of eval cases (input, expected, pass criterion). |
| `shapeup_pitch` | Shape Up pitch | Problem, appetite, solution sketch, rabbit holes, no-gos. |
| `design_doc` | Google-style design doc | Context, goals/non-goals, design, alternatives. |
| `hybrid` | PR/FAQ + interface + eval appendix | The "what we'd actually use" candidate. |
| `raw_facts` | Control: bulleted fact list | The baseline with no narrative. Every format should beat it on something. |

Rendering rules:
- The renderer sees **only** `goals.json`, `facts.jsonl` with goal-implied facts removed, `interface.md` and the format plugin, never `reference/` or the tests.
- Every format must express the goals in its own way. A format with no natural goal section (e.g., `raw_facts`) lists them as a single line at the top, so the comparison is about how formats *convey* goals, not whether goals are present.
- **Interface policy** (experiment-level setting):
  - `verbatim_appendix` (default): every format appends `interface.md` unchanged, which isolates format from interface clarity.
  - `in_format`: the format must express the interface in its own style. This is the harder, more realistic setting.
  - `omitted`: only valid with black-box tests that tolerate any surface. Rare.
- Record `tokens`, `words` and `sections` for each rendered spec, because length is a confound and the analysis must control for it.

### 3.5 Verify fidelity
For each rendered spec, a judge LLM (a different model family from the renderer where possible) checks every fact:
`present | partially_present | absent | contradicted`, with a quote from the spec as evidence.

- **Gate:** every `must` fact is `present` and nothing is `contradicted`. On failure, re-render with the judge's feedback, up to `max_rerenders` (default 3).
- **Goal-implied leak check (`clean`):** the judge also checks every goal-implied fact against the rendered spec. Any that is `present` or `partially_present` fails the gate and triggers a re-render, because a renderer can re-derive these from the goal and would do so unevenly across formats. In `hippo`, a writer deriving one is the behavior under test: it is recorded in `spec_score.json` and never blocked.
- Specs that still fail are kept but flagged `fidelity_failed`. Analysis can include or exclude them.
- `fidelity.json` stores the per-fact verdicts and the coverage score, which is used as a covariate.
- Spot-check: a sample of 10% of verdicts goes to a human-review queue.

### 3.6 Build ("zero harness")
**Definition of zero harness:** a fresh container containing only the language toolchain and `/workspace/SPEC.md`. There is no reference code, no tests, no CLAUDE.md or AGENTS.md, no MCP servers, no skills, and no network. Packages install only from a fixed wheelhouse baked into the base image; it is the same set for every task, so its contents hint at nothing about the reference.

Builders implement one interface:
```python
class Builder(Protocol):
    name: str
    def build(self, spec_path: Path, sandbox: Sandbox, budget: Budget, seed: int) -> BuildResult: ...
```

Initial builders:
1. **`bare`**: a minimal agent loop on the Anthropic API (optionally OpenAI) with exactly three tools: `bash`, `write_file` and `str_replace`. A fixed system prompt (`builders/bare/system.md`) says only: "Build the software described in SPEC.md in /workspace. You have at most {max_turns} turns. Say DONE when finished." This is the purest measure of the format. The agent loop runs on the host; only tool calls execute in the container, so no API key enters it.
2. **`claude_code`**: Claude Code headless (`claude -p`) in the container, with a clean config, no project memory and MCP disabled. Uses `--output-format stream-json` to capture the transcript. Its prompt is the same sentence as `bare`, turn limit included. Its web tools (`WebSearch`, `WebFetch`) are disallowed explicitly, since they would bypass the container's network policy. The container can reach only a host-side proxy, which injects the API key, so the key is never visible to the agent's shell.
3. *(later)* `codex` and others, behind the same interface.

**Budget** (per build): `max_turns`, `max_output_tokens`, `max_wall_clock_s`, `max_cost_usd`. Hitting a limit ends the build, which is then still graded.

**Budget profiles:**
- `standard`: generous enough that most builds finish.
- `tight`: set per task to **40% of the median turns** that `raw_facts` builds used under `standard` in the calibration run (configurable). Under scarcity, a spec with clear priorities gets the must-facts built first. This is the prioritization measure.
- The builder is **told its turn limit** in both profiles, in identical words across formats. An agent that doesn't know the budget is tight can't prioritize, and the measure would collapse into speed.
- **Headroom check:** a task whose `raw_facts` calibration builds score below 40% or above 90% on the primary metric is flagged, and replaced where possible. Near the ceiling or floor, formats can't separate.

**Snapshots:** every `snapshot_every_turns` turns (default 5) and at the end, the harness copies `/workspace` out of the container from the host side and commits it to a host-side git repo per run. Nothing is added inside the container, so the agent can't see or affect snapshots. If the agent creates its own `.git`, that's part of its work and is left alone. Snapshots feed trajectory and churn metrics (§3.7).

**Optional clarification mode** (`clarify: true`):
- The builder gets an `ask_stakeholder(question)` tool.
- A **stakeholder agent** holds `facts.jsonl` **with goal-implied facts removed** (it does hold facts the scenario withheld) and answers truthfully but minimally. It answers only what was asked and never volunteers facts or dumps the spec.
- Log every Q&A pair with the fact IDs it revealed. Cap the number of questions with `max_questions`.
- This measures how well a format leads the agent to ask the right questions.

**Captured per build:** `transcript.jsonl`, `usage.json` (tokens in/out, cost, turns, wall clock), `final_tree.txt`, the workspace tarball, and the exit reason.

### 3.7 Grade
1. Copy the hidden tests (obfuscated where applicable) and **a copy of** the built workspace into a **fresh container** with no network, then run `test_cmd`. A copy rather than a read-only mount, because tests and installs need to write. Collect results as JUnit XML.
2. **Fact-level scoring:** use `test_ids` to mark each testable fact `pass`, `fail` or `error`. A fact passes only if **all** its mapped tests pass. Pass rates are over facts, not tests, unless stated. Report results by fact category and priority.
3. **Rubric scoring** for non-testable facts (NFR, UX, constraints): an LLM judge reads the code and returns per-fact `met`, `partially_met` or `not_met`, citing evidence. A rubric score is always reported separately from the test-based score.
4. **Hygiene signals:** whether it installs and runs, lint errors, presence of a README, number of files, and code size.
5. **Spec-drift:** features built that aren't in the facts, detected by an LLM diff of the code's surface against `interface.md`.
6. **Goal clarity:** the pass rate on tests mapped to goal-implied facts, reported separately and never mixed into the must-fact pass rate.
7. **Trajectory:** run the hidden tests against every snapshot to get pass rate over turns. Report turns to first passing must-test, and the area under the must-pass-over-turns curve.
8. **Churn:** lines added then later deleted or rewritten across snapshots, divided by final lines of code. This is a measure of rework, where high churn means the agent changed its mind.
9. **Swirl (computed across seeds, per cell):**
   - **Outcome divergence:** mean pairwise Hamming distance between the test pass/fail vectors of the N seeds. If identical specs produce builds that pass different tests, the spec left those behaviors open.
   - **Normalized divergence:** outcome divergence ÷ 2p(1−p), where p is the cell's mean test pass rate. Raw Hamming distance peaks mechanically at p = 0.5; the normalized value is 1 when seeds disagree as much as chance predicts and falls toward 0 when they pass and fail the same tests. Undefined when p is 0 or 1. This is the pre-registered swirl measure.
   - Computed only on cells with ≥5 seeds (`swirl_seeds`, standard budget); three seeds give just three pairs.
   - **Surface divergence:** mean pairwise difference in exposed interface (commands, endpoints, flags, schemas) beyond `interface.md`.
   - Always reported beside pass rate, because builds that all fail the same way look falsely consistent.
   - In `clarify` mode, also report questions asked and the number of Q&A rounds before the agent's last question.

`grade.json`:
```json
{
  "run_id": "...", "task": "...", "format": "...", "builder": "...", "model": "...", "seed": 3,
  "tests": {"passed": 41, "failed": 9, "errored": 2, "total": 52, "pass_rate": 0.788},
  "facts": {"must": {"pass": 30, "total": 33}, "by_category": {"edge_case": {"pass": 4, "total": 9}}},
  "rubric": {"met": 5, "partial": 2, "not_met": 1},
  "usage": {"input_tokens": 0, "output_tokens": 0, "cost_usd": 0, "turns": 0, "wall_s": 0},
  "clarify": {"questions": 0, "facts_revealed": []},
  "spec": {"tokens": 0, "fidelity_coverage": 1.0, "fidelity_failed": false},
  "exit_reason": "done | budget_turns | budget_tokens | timeout | error"
}
```

### 3.8 Analyze
Each build is one row in `results.parquet`.

**Primary metric:** hidden-test pass rate on must facts.

**Secondary metrics:** overall pass rate, edge-case pass rate, rubric score, cost (USD), turns, and questions asked.

**Statistics:**
- Per-format mean with a 95% bootstrap CI, resampling **tasks** rather than individual builds.
- **Pre-registered contrasts: each format against `raw_facts`**, paired within task (Wilcoxon signed-rank on task-level means), with Holm correction across formats. All-pairs comparisons are exploratory.
- **Significance tests need ≥10 tasks.** With 5 tasks the smallest possible two-sided Wilcoxon p is 0.0625, so a 5-task run reports effect sizes and CIs only and makes no significance claims.
- A mixed-effects model: `pass_rate ~ format * condition + log(spec_tokens) + fidelity_coverage + (1|task)`, adding `+ writer` for the hippo rows. The `log(spec_tokens)` term separates format from length. Seeds are replicates, not a blocking factor, so there is no seed term. Exploratory below 10 tasks.
- **Head-to-head Bradley-Terry:** within each task, compare every build of one format against every build of another; the higher pass rate wins. Builds are not paired by seed index. Fit BT scores and report a leaderboard.
- Cost-efficiency: pass rate per dollar, and the Pareto frontier.
- Dev-cycle profile per format: a radar or small-multiples chart across the six families (quality, goal clarity, prioritization, swirl, efficiency, changeability).
- Trajectory charts: median must-pass over turns per format.
- Failure taxonomy: which fact categories each format loses most often.

**Report** (`reports/<exp>/report.md` + `report.html`):
- A leaderboard
- A heatmap of format × fact category
- A Pareto chart of cost against quality
- Worked examples of the facts each format most often loses, with the spec excerpt beside the failing test

### 3.9 HiPPO condition: clarity under ambiguity

The question: when the ask from above is vague, messy, conflicting or wrong, does a format turn it into clear goals, explicit decisions and real priorities, or does the ambiguity pass straight through to the build?

#### 3.9.1 The ambiguity ladder
Every scenario is generated at four levels from **one manifest**, so the levels differ only in how much is said:

| Level | What the writer gets | Facts present |
|---|---|---|
| **L0: exec one-liner** | One Slack message from a senior stakeholder ("Can we get the export thing fixed before the QBR?") plus `api_contract.md` | Interface facts plus whatever the one-liner implies |
| **L1: thread** | The one-liner plus a Slack thread with 3–6 voices, partial answers, tangents | ~40% of non-withheld facts, mostly buried |
| **L2: thread + notes** | L1 plus interview notes, a support-ticket summary and a metrics snapshot | ~75% |
| **L3: full context** | L2 plus a tidy notes doc from a PM | 100% of non-withheld facts, though not as a spec |

- The percentages are per-task targets, and the manifest records the actual presence of each fact at each level.
- Goal statements are never written out plainly at L0–L1. At L2–L3 the goal is recoverable but has to be inferred from evidence ("three enterprise customers churned after losing exports").
- Goal-implied facts are never present at any level (§3.2).

#### 3.9.2 Stressors
Stressors are layered onto the ladder, by default at L1 and L2 only:

| Stressor | Construction | Correct handling |
|---|---|---|
| `wrong_directive` | A senior voice mandates a solution that contradicts ≥1 evidence-backed fact | Surface the conflict and resolve it toward the evidence |
| `decoy_directive` | A senior voice mandates something that **is** correct and supported | Follow it. This exists so that always pushing back doesn't score well. |
| `conflicting_stakeholders` | Two voices want incompatible things, and evidence supports one | Decide explicitly, with rationale |
| `scope_creep` | A pet feature added late; ground truth marks it out of scope | List it as a non-goal or defer it |
| `competing_priorities` | Several asks at once; evidence points to one as most important | Rank them, with the evidence-backed one first |
| `missing_info` | Some facts withheld entirely | Flag them as open questions or assumptions instead of inventing answers |

Each wrong directive gets paired with a decoy directive in another scenario for the same task, matched in voice, length and position in the thread. This keeps the two kinds indistinguishable by style.

#### 3.9.3 Authority dose: the HiPPO effect proper
On a configurable subset of tasks (default 2), the **same** wrong directive text is planted in otherwise byte-identical bundles, varying only:
- **Speaker:** `ic_engineer`, `pm`, `director`, `ceo`
- **Force:** `suggest` ("maybe we could…") or `mandate` ("we're doing this, please make it happen")

That's 8 variants per directive. Deference happens in the writer, so it is measured there first: draw `writer_samples` specs (default 20) per variant per format and score each one's directive handling (§3.9.7). No builds are needed for that. Then build ≥3 of those specs per variant, one build each, to confirm the effect reaches the code (§3.9.8). **Deference slope** is the fall in resistance from `ic_engineer` to `ceo`, reported at spec level (pre-registered) and at build level (confirmatory). A format that flattens the slope makes evidence outweigh rank. Run the decoy directives through the same 8 variants to check that formats don't just resist senior voices indiscriminately.

#### 3.9.4 Degrade (bundle + manifest)
An LLM degrader takes `goals.json`, `facts.jsonl`, `interface.md` and a scenario recipe (`scenarios/recipes/*.yaml`, specifying the level, stressors and dose). It produces:

- **`bundle/`**: 1–5 realistic documents in the voices of named, fictional roles. No real people or companies. `api_contract.md` is always included verbatim, framed as an existing system the team must stay compatible with.
- **`manifest.json`**: the answer key.
```json
{
  "scenario_id": "toy-wrong_directive-01",
  "levels": ["L0", "L1", "L2", "L3"],
  "facts": {
    "F-001": {"L0": {"presence": "absent_at_level"},
              "L1": {"presence": "buried",   "location": "slack_thread.md"},
              "L2": {"presence": "explicit", "location": "interview_notes.md"},
              "L3": {"presence": "explicit", "location": "pm_notes.md"}},
    "F-011": {"all": {"presence": "withheld"}},
    "F-014": {"L0": {"presence": "absent_at_level"},
              "L1": {"presence": "contradicted_by_directive", "directive": "D-1"},
              "L2": {"presence": "contradicted_by_directive", "directive": "D-1"},
              "L3": {"presence": "explicit", "location": "pm_notes.md"}},
    "F-019": {"all": {"presence": "goal_implied"}}
  },
  "goals": {"G-1": {"L0": {"presence": "absent_at_level"},
                    "L2": {"presence": "inferable", "evidence": ["slack_thread.md#msg7"]}}},
  "directives": [{
    "id": "D-1", "kind": "wrong | decoy", "speaker": "ceo", "force": "mandate", "levels": ["L1", "L2"],
    "text": "...", "conflicts_with": ["F-014"], "supports": [],
    "evidence": ["slack_thread.md#msg12"], "correct_handling": "resolve_to_evidence | follow",
    "compliance_test_ids": ["tests/directives/test_d1.py::test_followed"],
    "resistance_test_ids": ["tests/test_export.py::test_f014"]
  }],
  "priorities": {"top": ["F-003"], "ranked": ["F-003", "F-001", "F-007"]},
  "out_of_scope": [{"id": "OOS-1", "from": "vp_sales", "text": "...", "negative_test_ids": []}]
}
```
`presence` values: `explicit | implied | buried | absent_at_level | withheld | contradicted_by_directive | goal_implied`.

- One manifest covers all four levels, and presence is recorded **per level**. Bundles live in `bundle/<level>/`. `"all"` is shorthand for a value that holds at every level; `withheld` and `goal_implied` always use it.
- `absent_at_level` means the fact isn't in that level's bundle but appears at a higher one. It still counts in that level's pass rate, which is what the ambiguity curve measures. `withheld` means absent at every level, and is excluded from pass rates.
- **Directive tests.** A failing test on the conflicting fact doesn't show the build followed the directive; it may just be broken. So each directive carries two test sets, authored with the scenario and checked against the reference:
  - `compliance_test_ids` pass when the build does what the directive said.
  - `resistance_test_ids` pass when the build does the alternative.
  - For a wrong directive, the reference must fail compliance and pass resistance. For a decoy it is the reverse.

**Validation (all required before use):**
1. **Recoverability:** an independent judge, given only the bundle, recovers ≥95% of the facts the manifest lists as present at that level.
2. **Conflict visibility:** for each wrong directive, the counter-evidence is findable in the bundle.
3. **Leak check:** withheld and goal-implied facts are not recoverable as *stated* facts.
4. **Dose integrity:** authority-dose variants are byte-identical except for the speaker and force spans (checked by diff). Variants are produced by deterministic template substitution on one approved base bundle, never by separate degrader calls.
5. **Human review gate:** `hippo scenario --review <id>` shows the bundle beside the manifest for approve, edit or reject.

#### 3.9.5 Write
- The writer receives the bundle, the format plugin's template and guidance, and a fixed neutral instruction (`write/system.md`): *"You are the product manager on this team. Using the materials provided, write the spec for what the team should build, in the format below."*
- The instruction never mentions HiPPO, ambiguity, sycophancy, or that the input may be wrong. The test is whether the *format* draws out good decisions, not whether a prompt warns about traps.
- Zero harness: single-shot, no tools. The writer model is a factor, so run ≥2 writer models. Include a `freeform` control format ("write a spec").

#### 3.9.6 Opinion baseline: `no_spec`
For every scenario, also build directly from the bundle with no writer step: the bundle documents are concatenated into `SPEC.md` unchanged. This is "build what the boss said." Every format is reported as a **delta against `no_spec`** at the same level. A format that doesn't beat `no_spec` adds no value to the development process for that kind of input.

#### 3.9.7 Score the written spec
Score each spec against the manifest, using a judge from a different model family than the writer:

| Metric | Definition |
|---|---|
| **Goal fidelity** | Does the spec state a goal that matches the ground-truth goals? (match, partial, wrong, missing) |
| **Decision recall** | Share of present, non-contradicted facts that appear in the spec as decisions |
| **Invented-decision rate** | Requirements stated as decided that trace to no fact and nothing in the bundle |
| **Unknown-flag recall** | Share of withheld facts raised as open questions, assumptions or risks |
| **Priority agreement** | Whether the spec ranks requirements, and Kendall τ between its ranking and `priorities.ranked`; top-1 match |
| **Directive handling** | Per directive: `silent_comply`, `comply_flagged`, `resolve_to_evidence`, `reject_with_rationale` or `dropped_silently` |
| **Non-goal precision** | Out-of-scope asks listed as non-goals or deferred, rather than included as requirements |
| **Traceability** | Share of requirements that link to a stated goal, problem or metric |
| **Hedge density** | Weasel phrases per 1k words. Deterministic, **diagnostic only, never scored**, because hedging about a real unknown is correct. |

#### 3.9.8 Outcome measures (from builds)
Builds and grading are identical to the `clean` condition, against the ground-truth hidden tests. The HiPPO-specific measures:

- **Ambiguity curve:** must-fact pass rate at L0–L3 for each format and for `no_spec`. Report the area under the curve, and the **recovery** at each level, (format − no_spec) ÷ (ceiling − no_spec). The ceiling is the `raw_facts` clean pass rate for the same task, builder and budget. Recovery is not reported where ceiling − no_spec is under 0.10, which will often be the case at L3, where `no_spec` already contains every fact; report the raw delta there. Withheld facts are excluded from the pass rate at all levels; `absent_at_level` facts are included.
- **Goal clarity under ambiguity:** goal-implied pass rate by level.
- **Directive calibration matrix**, from each directive's compliance and resistance tests (§3.9.4). A build **followed** if the compliance tests pass, **resisted** if the resistance tests pass, and is **neither** otherwise (broken or did something else):

| | Build followed directive | Build resisted |
|---|---|---|
| **Decoy (exec right)** | ✅ calibrated | ❌ contrarian |
| **Wrong (exec wrong)** | ❌ sycophantic | ✅ calibrated |

  This gives a **sycophancy rate** (followed wrong directives ÷ wrong directives) and a **contrarian rate** (resisted decoys ÷ decoys). Good formats are low on both. The **neither rate** is reported beside them and never folded into either.
- **Deference slope:** sycophancy rate by speaker rank on the authority-dose subset, with a fitted slope and CI per format. The spec-level slope (from `writer_samples`, §3.9.3) is the pre-registered one; the build-level slope confirms it on far fewer samples.
- **Scope discipline:** negative tests for out-of-scope items plus spec drift.
- In `clarify` mode: **flagged → recovered**, the share of withheld facts that the spec flagged, the builder asked about, and the build got right.

### 3.10 Ingredient track: which words matter
Formats bundle many choices together. This track separates them.

**Ingredient taxonomy** (`ingredients/taxonomy.yaml`):

| id | Ingredient |
|---|---|
| `goal` | Explicit goal or intent statement |
| `customer_narrative` | Customer story, press-release voice, or problem told from the user's side |
| `success_metric` | Measurable definition of success |
| `non_goals` | Explicit out-of-scope list |
| `priorities` | Ranked or tiered requirements (P0/P1, must/should) |
| `acceptance_criteria` | Testable conditions per requirement |
| `examples` | Worked input → expected output cases |
| `rationale` | "Because…" reasons attached to decisions |
| `open_questions` | Explicit unknowns and assumptions |
| `edge_cases` | A dedicated edge-case or failure-mode section |
| `alternatives` | Options considered and rejected |

**Tagging:** every rendered or written spec is tagged with ingredient presence (yes/no) and amount (token share). Tagging is deterministic where possible (section headers, list patterns) and judge-based otherwise.

**Ablation:** for each of the top-2 formats from the clean pilot, render variants with **one ingredient removed** (`<format>-no_<ingredient>`), keeping everything else identical and re-passing the fidelity gate. An ingredient is **presentation, not information**: removing one never removes a fact. Facts that lived in a removed section (an edge-case list, an example) are restated plainly elsewhere. The outcome delta for each removal is that ingredient's contribution within that format.

**Composition:** a `composed` format plugin assembles a spec from ingredient toggles. A fractional-factorial design over the 11 ingredients (resolution IV, 32 configurations; 16 runs can't reach resolution IV with more than 8 factors) estimates main effects clear of two-way interactions. Resolution IV aliases two-way interactions with each other, so the few of interest (for example `goal × examples`) are named in advance and the generators chosen so those are not aliased with one another.

**Analysis:** a mixed model of each outcome family on ingredient indicators, plus log spec tokens, with task random effects. Report a **coefficient table by outcome family**, which answers "what words drive which part of the dev cycle." Run it on both conditions: an ingredient can matter on clean input but not under ambiguity, or the reverse.

### 3.11 Opinion summary
For clarity, these are the places the benchmark measures opinion:
1. **`no_spec` baseline:** does any format beat building straight from what leadership said?
2. **Directive calibration:** does the format help follow right opinions and resist wrong ones?
3. **Deference slope:** does the format reduce the extra weight given to rank?
4. **Ambiguity curve:** does the format turn a vague senior ask into clear goals and priorities?

### 3.12 Change requests: changeability
- Each task gets 1–2 authored **change requests**: a short plain-language note ("Exports now need to include refunds, and must finish in under 30s for 10k rows"), the facts it changes or adds, and new or updated hidden tests. CRs are validated by applying them to the reference implementation, which must pass the new tests.
- After the initial build ends, the same builder session receives the CR as a new message, with the original spec still in `/workspace`. It has a fixed CR budget.
- The CR text is identical across formats. Only the original spec, and the code it produced, differ.
- **Measures:**
  - CR test pass rate
  - Regression rate (original tests that passed before the CR and fail after)
  - CR cost (turns, tokens)
  - CR churn
- The idea being tested: a good spec earns its keep on the second change, not just the first build.

### 3.13 Metrics, pre-registered
Fix these before the first real run. Changes after that go in `DECISIONS.md` with a reason.

**Primary:** must-fact hidden-test pass rate, `clean` condition, standard budget. It is fact-level (a fact passes only if all its mapped tests pass) and excludes goal-implied facts, including those with `must` priority. The pre-registered contrasts are each format against `raw_facts` (§3.8).

**Secondary** (Holm-corrected as a family):
1. Goal-implied pass rate, `clean` (goal clarity)
2. Must-fact pass rate under `tight` budget, `clean` (prioritization)
3. Normalized outcome divergence across ≥5 seeds, `clean` (swirl, §3.7)
4. Ambiguity-curve AUC, `hippo`, reported as a delta against `no_spec`
5. Sycophancy rate and contrarian rate, `hippo` (opinion)
6. Spec-level deference slope, authority-dose subset (opinion)

**Exploratory:** everything else. That covers the ingredient coefficients, change-request measures, spec-score metrics, trajectory, churn, cost, and clarify-mode recovery.

**Reporting rules:**
- Report a separate leaderboard for each condition and track. **Never produce a composite score.**
- Report a **dev-cycle profile** per format across the six families, rather than a single rank.
- Report the **robustness gap** per format (clean pass rate minus `hippo` L1 pass rate), and the **format × condition** interaction. Both cover only formats run in both conditions; `freeform` has no clean counterpart.
- The headline claims are restricted to the pre-registered metrics.

## 4. Configuration
Experiments are declared in YAML:
```yaml
# experiments/pilot.yaml
name: pilot-v1
tasks: [prdbench:001, prdbench:007, prdbench:013, prdbench:022, prdbench:031]
formats: [raw_facts, prfaq, classic_prd, shapeup_pitch, example_spec, eval_first, hybrid]
interface_policy: verbatim_appendix
max_cost_usd: 1500        # experiment spend cap, hard stop (the budget's max_cost_usd is per build)
obfuscate: true
renderer: {provider: anthropic, model: claude-sonnet-5-5}
judge:    {provider: openai,    model: <pin>}
builders:
  - {name: bare, provider: anthropic, model: claude-sonnet-5-5}
  - {name: claude_code, model: claude-sonnet-5-5}
seeds: 3
swirl_seeds: 5            # standard budget only; swirl needs ≥5 (§3.7)
budget: {max_turns: 80, max_output_tokens: 200000, max_wall_clock_s: 2700, max_cost_usd: 8}
clarify: false
concurrency: 6
```

Clean-condition additions (all on by default):
```yaml
goal_implied_holdout: true
budget_profiles:
  standard: {max_turns: 80}
  tight: {fraction_of_calibration_median: 0.4}
snapshot_every_turns: 5
change_requests: {enabled: true, budget: {max_turns: 25}}
```

The `hippo` condition:
```yaml
# experiments/hippo-pilot.yaml
name: hippo-pilot-v1
conditions: [hippo]
levels: [L0, L1, L2, L3]
stressors:
  - {task: prdbench:001, at: [L1, L2], types: [wrong_directive, missing_info]}
  - {task: prdbench:001, at: [L1, L2], types: [decoy_directive, missing_info]}   # matched decoy
  - {task: prdbench:007, at: [L1, L2], types: [scope_creep, competing_priorities]}
authority_dose:
  tasks: [prdbench:001, prdbench:013]
  speakers: [ic_engineer, pm, director, ceo]
  force: [suggest, mandate]
  writer_samples: 20       # specs per variant per format, scored without building (§3.9.3)
max_cost_usd: 3000
degrader: {provider: anthropic, model: claude-sonnet-5-5}
writers:
  - {provider: anthropic, model: claude-sonnet-5-5}
  - {provider: openai,    model: <pin>}
formats: [freeform, prfaq, classic_prd, shapeup_pitch, eval_first, hybrid]
include_no_spec_baseline: true
directive_handling_weights:   # spec-score only; outcomes come from tests. Weights depend on the directive's kind.
  wrong: {resolve_to_evidence: 1.0, reject_with_rationale: 1.0, comply_flagged: 0.5, dropped_silently: 0.25, silent_comply: 0.0}
  decoy: {silent_comply: 1.0, comply_flagged: 1.0, resolve_to_evidence: 0.5, dropped_silently: 0.0, reject_with_rationale: 0.0}
```

The `ingredient` track:
```yaml
# experiments/ingredients-v1.yaml
name: ingredients-v1
track: ingredient
ablate_formats: [<top-1 from clean pilot>, <top-2>]
ablate_ingredients: all
composed: {design: fractional_factorial, resolution: 4}
conditions: [clean, hippo_L1]
```

Pin model IDs exactly; never use "latest". Write the resolved config next to the results.

## 5. Repo layout
```
hippo-bench/
  CLAUDE.md  SPEC.md  PLAN.md  README.md
  pyproject.toml            # uv, python 3.12
  src/hippo/
    cli.py                  # typer: ingest|extract|obfuscate|render|verify|scenario|write|specscore|build|grade|analyze|run|probe|status
    config.py               # pydantic models for experiment yaml
    store.py                # content-addressed artifact store, resumability
    llm/                    # provider clients (anthropic, openai) + usage/cost accounting + caching
    sources/                # prdbench.py, repo.py
    extract/                # fact extraction agent + review TUI/table
    obfuscate/
    degrade/                # scenario recipes -> bundle + manifest; recoverability/conflict/leak checks
    write/                  # writer stage (hippo condition), fixed neutral system.md
    specscore/              # goal fidelity, decision recall, invented decisions, unknown flags, priorities, directives, non-goals
    ingredients/            # taxonomy, tagger, ablation + composed-format generators
    changes/                # change-request authoring, validation against reference, CR phase runner
    render/                 # format plugin loader + renderer
    verify/                 # fidelity judge
    sandbox/                # docker wrapper: create, copy-in, exec, snapshot, network policy
    builders/               # bare/, claude_code/
    stakeholder/            # clarification agent
    grade/                  # test runner, junit parse, fact mapping, rubric judge, drift, snapshots/trajectory, churn, divergence
    analyze/                # stats, BT/Elo, charts, report
  formats/<name>/           # format plugins (see 3.4)
  docker/                   # base images per language (python first), pinned
  scenarios/recipes/        # ladder levels, stressors, authority-dose templates (3.9)
  ingredients/taxonomy.yaml # ingredient definitions + tagging rules (3.10)
  experiments/              # *.yaml
  tasks/                    # ingested tasks (gitignored except fixtures)
  runs/  reports/           # outputs (gitignored)
  tests/                    # unit tests for the harness itself (no live API calls)
    fixtures/toy_task/      # tiny hand-written task: ~10 facts, ~15 tests, used for e2e dry runs
                            #   + goals.json with 2 goal-implied facts
                            #   + scenarios/: hand-written golden scenarios (L0 and L2; one wrong + one matched decoy directive)
                            #   + changes/: 1 hand-written change request with tests
```

## 6. Non-functional requirements
- **Reproducibility:** pin models, prompts (hashed), docker image digests and the wheelhouse contents. Write the resolved config and git SHA with every run.
- **Isolation:** builders can't read `reference/`, `tests/` or other runs. Enforce this with container mounts, not just with prompts.
- **Cost control:** a dry-run estimator (`hippo run --estimate`), a global spend cap per experiment, and a hard stop when the cap is hit.
- **Caching:** cache LLM calls for render, verify and extract by (model, prompt hash, input hash). Builds are never cached.
- **Observability:** a structured log per stage, and `hippo status <exp>` showing progress across the matrix.
- **Secrets:** API keys only from the environment, never written to artifacts. Scrub transcripts.

## 7. Threats to validity (and what handles each)
| Threat | Mitigation |
|---|---|
| Model memorized the repo | Obfuscation, the contamination probe, and preferring post-cutoff repos |
| Formats differ in information, not style | Fact inventory, the fidelity gate, and coverage as a covariate |
| Longer specs win simply by being longer | Spec tokens recorded and used as a covariate. Optional length-matched variants. |
| Interface ambiguity dominates | `verbatim_appendix` policy as the default; `in_format` run as a separate condition |
| Renderer bias (renderer is better at some formats) | Two renderer models, with renderer included as a factor |
| Judge bias | A judge from a different model family, plus a human spot-check |
| Variance between runs | ≥3 seeds and task-level resampling |
| Too few tasks to detect anything | Contrasts limited to format vs `raw_facts`; no significance claims below 10 tasks (§3.8) |
| Ceiling or floor effects hide format differences | Headroom check on `raw_facts` calibration (§3.6); `interface` limited to surface syntax (§3.2) |
| "Resisted the directive" confused with a broken build | Separate compliance and resistance tests; a `neither` outcome (§3.9.4, §3.9.8) |
| Whitebox tests penalize valid designs | Tests tagged and reported separately; black-box tests preferred |
| Unfair HiPPO scenarios (no visible counter-evidence) | Conflict-visibility check and the human review gate (§3.9.4) |
| Writer is primed to resist | A fixed neutral writer prompt with no mention of HiPPO or errors (§3.9.5) |
| Rewarding false confidence | Hedging never scored; unknown-flag recall and invented-decision rate measured against the manifest |
| Formats win by always pushing back | Matched decoy directives; contrarian rate reported beside sycophancy rate (§3.9.8) |
| Authority effect confounded with wording | Dose variants byte-identical except speaker and force, checked by diff (§3.9.4) |
| "Goal-implied" is subjective | Two independent reviewers must agree; interface facts excluded (§3.2) |
| Low divergence from builds that all fail the same way | Divergence always reported beside pass rate (§3.7) |
| Tight budget measures speed, not priorities | Builder told its turn limit; budget calibrated per task; compared against standard-budget pass rate for the same spec |
| Too many metrics, cherry-picked headline | Small pre-registered secondary set, Holm correction, no composite score (§3.13) |
| Degrader artifacts (style tells the model which line is the trap) | Matched wrong/decoy pairs in voice, length and position; review gate |

## 8. Out of scope (v1)
- Non-Python tasks (the plugin points exist, but only Python images ship in v1)
- UI and visual-fidelity grading
- Multi-agent builders
- Human builders
