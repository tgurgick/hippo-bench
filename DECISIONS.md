# DECISIONS

Changes to `SPEC.md` and the reasons for them. One entry per decision: date, issue, decision, rationale. Newest at the bottom.

All entries below come from the pre-build design review on 2026-11-28. Entries marked **(your call)** picked a default that costs money or changes scope; revisit them before M7.

---

## D-001 · 2026-11-28 · Pre-registered contrasts and the 5-task pilot
- **Issue:** Wilcoxon signed-rank on 5 task-level means has a minimum two-sided p of 0.0625, so the pilot could never reach significance, least of all after Holm correction over 21 format pairs. The M7 stop rule ("CIs overlapping throughout") would fire almost by construction.
- **Decision:** The pre-registered contrasts are each format against `raw_facts`; all-pairs comparisons are exploratory. No significance claims below 10 tasks. The 5-task pilot estimates effect sizes, and the M7 decision point uses an effect-size rule (≥10 points over `raw_facts`, same direction on ≥4 of 5 tasks). A confirmatory clean run of ≥10 tasks is sized from the pilot.
- **Rationale:** Keeps the pilot cheap while making its stop rule answerable. Six contrasts under Holm need p < 0.0083, which 10 tasks can reach.
- **(your call)** The 10-point threshold and the 4-of-5 rule are my defaults.

## D-002 · 2026-11-28 · Mixed model and Bradley-Terry pairing
- **Issue:** The Anthropic API has no seed parameter, so a seed is only a replicate index. `(1|task:seed)` and seed-paired Bradley-Terry treated it as a real block.
- **Decision:** Drop the seed term from the mixed model. Bradley-Terry compares all cross-format build pairs within a task. "Seed" is defined as a replicate index in §1.
- **Rationale:** Pairing builds by an arbitrary index adds noise and implies structure that isn't there.

## D-003 · 2026-11-28 · Builders are told their turn limit
- **Issue:** Under `tight`, an agent that doesn't know its budget can't prioritize, so the measure was speed.
- **Decision:** The builder prompt states `max_turns` in both profiles, in identical words across formats and builders.
- **Rationale:** Prioritization is only observable when scarcity is known. This changes the "says only" builder prompt in §3.6.

## D-004 · 2026-11-28 · Goal-implied facts: two leaks closed
- **Issue:** (a) The clarify-mode stakeholder held the full `facts.jsonl`. (b) A renderer can re-derive goal-implied facts from the goal and write them into the spec, unevenly across formats. (c) It was unstated whether the primary metric included goal-implied `must` facts or whether a test could map to both kinds.
- **Decision:** (a) The stakeholder holds facts with goal-implied ones removed. (b) In `clean`, a goal-implied fact found in a rendered spec fails the fidelity gate; in `hippo` it is recorded, not blocked, because deriving it is the writer's job. (c) The primary metric excludes goal-implied facts, and a test maps to one kind only.
- **Rationale:** Goal clarity must measure what the builder infers from the goal, not what leaked.

## D-005 · 2026-11-28 · Directive compliance and resistance tests
- **Issue:** The calibration matrix inferred "followed the directive" from a failing test on the conflicting fact, which a merely broken build also produces.
- **Decision:** Each directive carries `compliance_test_ids` and `resistance_test_ids`, checked against the reference. Outcomes are followed, resisted or neither; the neither rate is reported separately.
- **Rationale:** Separates sycophancy from incompetence. Costs some test authoring per scenario.

## D-006 · 2026-11-28 · Deference measured at spec level first
- **Issue:** Deference happens in the writer, but the design sampled it through 3 builds per variant on 2 directives. It also didn't say whether a hippo seed resamples the writer.
- **Decision:** Draw `writer_samples` (default 20) specs per dose variant per format and score directive handling without building. The spec-level slope is the pre-registered secondary; the build-level slope (3 specs per variant, one build each) confirms it. A hippo seed is a fresh writer sample plus one build.
- **Rationale:** Writer calls are cheap and builds are not. 1,920 specs give a usable slope; 288 builds alone do not.

## D-007 · 2026-11-28 · Manifest records presence per level
- **Issue:** "One manifest, four levels" contradicted the schema, which had one `level` and one `presence` per fact. Nothing distinguished "not said at L0" from "withheld".
- **Decision:** Presence is per level, with `"all"` as shorthand. New value `absent_at_level`: counted in that level's pass rate. `withheld` is absent everywhere and excluded.
- **Rationale:** The ambiguity curve depends on exactly this distinction.

## D-008 · 2026-11-28 · Recovery formula
- **Issue:** "L3 clean ceiling" was undefined, and the denominator approaches zero where `no_spec` already has every fact.
- **Decision:** Ceiling is the `raw_facts` clean pass rate for the same task, builder and budget. Recovery is not reported where ceiling − no_spec < 0.10; the raw delta is reported instead.
- **Rationale:** Avoids unstable or negative ratios.

## D-009 · 2026-11-28 · Swirl: normalized, and needs 5 seeds
- **Issue:** Raw Hamming distance peaks mechanically at a 50% pass rate, and 3 seeds give 3 pairs.
- **Decision:** The pre-registered swirl measure is outcome divergence ÷ 2p(1−p). It is computed on cells with ≥5 seeds (`swirl_seeds: 5`, standard budget).
- **Rationale:** Separates "the spec left it open" from "the task is half-hard".
- **(your call)** This raises the clean pilot from 210 to 280 builds.

## D-010 · 2026-11-28 · Ceiling risk: interface scope and headroom check
- **Issue:** The fidelity gate plus a verbatim interface appendix makes formats near-identical in information, so differences may vanish at the ceiling.
- **Decision:** `interface` facts cover surface syntax only. Tasks whose `raw_facts` calibration scores fall outside 40–90% are flagged and replaced where possible.
- **Rationale:** Keeps behavior in the part of the spec the formats differ on, and keeps room to measure.

## D-011 · 2026-11-28 · Sandbox: network, packages, keys, grading mount
- **Issue:** (a) "Pinned mirror or pre-cache" was in no milestone, and a per-task package set would hint at the reference's dependencies. (b) `claude_code` needs API access from a "no web" container, which would expose the key to the agent's shell, and its web tools bypass container network policy. (c) A read-only workspace mount breaks tests that write files or install the build.
- **Decision:** (a) No network; one fixed wheelhouse in the base image for all tasks. (b) A host-side proxy injects the key; web tools are disallowed. (c) Grading copies the workspace into a fresh no-network container.
- **Rationale:** Isolation and secrets are correctness requirements here.

## D-012 · 2026-11-28 · Fractional factorial needs 32 runs
- **Issue:** Resolution IV with 11 factors is impossible in 16 runs (the limit is 8 factors). Resolution IV also aliases two-way interactions with each other.
- **Decision:** 32 configurations. Interactions of interest are named in advance and kept clear of one another. Ingredients are presentation only: removing one never removes a fact.
- **Rationale:** Otherwise main effects are confounded with interactions, and ablations confound wording with information.
- **(your call)** The composed run goes from 240 to 480 builds.

## D-013 · 2026-11-28 · Format lists and directive weights
- **Issue:** The clean pilot and the hippo pilot ran different formats, so the robustness gap was undefined for some. `ai_prd`'s AI-specific sections are padding on non-AI tasks. `directive_handling_weights` only made sense for wrong directives.
- **Decision:** The clean pilot swaps `ai_prd` for `shapeup_pitch`, so every hippo format except `freeform` has a clean counterpart. `ai_prd` stays as a plugin but leaves the pilot. Weights are given per directive kind.
- **Rationale:** Makes the cross-condition comparisons well defined without adding builds.
- **(your call)** Swapping `ai_prd` out of the pilot.

## D-014 · 2026-11-28 · Experiment-level spend cap in config
- **Issue:** `CLAUDE.md` requires an experiment `max_cost_usd`, but the example configs had only the per-build cap.
- **Decision:** Added a top-level `max_cost_usd` to the example configs.
- **Rationale:** At the $8 per-build cap, the planned builds have a worst case well into five figures.
- **(your call)** The $1,500 and $3,000 values are placeholders, not estimates. Set them from `--estimate`.

## D-015 · 2026-11-28 · PRDBench spike before M2
- **Issue:** Not verified that PRDBench tasks ship deterministic, executable, black-box tests.
- **Decision:** A half-day spike opens M2. If the tests aren't usable, pilot tasks come through the `repo` adapter.
- **Rationale:** The whole grading design depends on hidden tests that run unattended.

## D-016 · 2026-11-28 · `pyyaml` added as a dependency
- **Issue:** `CLAUDE.md`'s dependency list has no YAML parser, but SPEC §4 declares experiments, tasks and format plugins in YAML.
- **Decision:** Added `pyyaml`. Added to `CLAUDE.md`'s list.
- **Rationale:** Implied by the spec; there is no stdlib alternative.
- **(your call)** Added without asking, because the goal was set to run unattended.

## D-017 · 2026-11-28 · Analysis dependencies deferred
- **Issue:** `pandas`, `pyarrow`, `scipy`, `statsmodels` and `matplotlib` are on the approved list but nothing uses them before M6.
- **Decision:** Not declared in `pyproject.toml` yet. Results are written as `results.jsonl`; parquet arrives with M6.
- **Rationale:** Keeps the install small until the code needs them.

## D-018 · 2026-11-28 · Artifact layout under one store root
- **Issue:** SPEC §2 writes paths like `runs/<run_id>/` and `specs/<format>/spec.md`; `CLAUDE.md` says every artifact goes through the content-addressed store.
- **Decision:** Everything lives under one root (`artifacts/` by default): `specs/<key>/`, `runs/<key>/`, `grades/<key>/`, `logs/<stage>.jsonl`, and `reports/<experiment>/<pass>/`. The run id is the first 16 hex characters of the build key. Reports are the one human-named path.
- **Rationale:** Satisfies both documents; keys make stages resumable.

## D-019 · 2026-11-28 · Pass labels for repeated builds
- **Issue:** Stages are resumable, so re-running an experiment skips finished builds. There was no way to ask for a fresh, independent pass.
- **Decision:** `hippo run --pass-label <name>` adds the label to the build key. A new label rebuilds and regrades; rendered specs are reused. Reports are written per label.
- **Rationale:** Builds are never cached across passes, but a crashed pass can still resume.

## D-020 · 2026-11-28 · A local sandbox exists, for the mock provider only
- **Issue:** Unit tests may not need Docker, so they need a fake `Sandbox`. A temp-directory sandbox has no isolation at all.
- **Decision:** `LocalSandbox` ships in `src/hippo/sandbox/local.py`. The pipeline raises if `sandbox: local` is combined with any non-mock provider; a test asserts it.
- **Rationale:** A real builder in a local sandbox could read this repo, which would break the isolation requirement.

## D-021 · 2026-11-28 · Builder details the spec left open
- **Issue:** The Messages API needs a first user turn; the spec defines only the system prompt. The spec also asks for a workspace tarball, and doesn't say what ends a build that stops calling tools without saying DONE.
- **Decision:** The first user message is the fixed string `Begin.`. The final workspace is stored as a directory (`runs/<key>/workspace/`) beside the snapshot repo, not as a tarball. A turn with no tool calls ends the build as `done`. Tool output returned to the model is clipped at 10,000 characters, with a visible marker.
- **Rationale:** Smallest choices that keep the builder prompt content-free.

## D-022 · 2026-11-28 · Mock provider and scripted builders
- **Issue:** Unit tests can't call live APIs, and no API key was available for the first end-to-end passes.
- **Decision:** The `mock` provider echoes a format's skeleton when rendering, and as a builder replays a directory of files through `write_file` calls (`model: "script:<dir>"`). The toy task ships two scripts: the reference, and a naive build that meets the stated must-facts but misses both goal-implied facts and one should-fact.
- **Rationale:** Exercises every stage, including the separation of must-fact and goal-implied scores, at no cost. It says nothing about how a real model behaves.

## D-023 · 2026-11-28 · Known gaps left for later milestones
- **Base image digest:** fixed; `docker/python/Dockerfile` now pins the base by digest.
- **Prompt caching:** the Anthropic client doesn't use it yet, so cost accounting is exact but builds cost more than they need to. Revisit in M5 with cache-aware accounting.
- **Cost estimate:** the expected figure is 40% of each build's cap, a placeholder until M5 calibrates it.
- **Token counts:** spec length is characters ÷ 4 until M3.
- **OpenAI client:** text only, no tools. Its models have no prices on file, so they can't be used for paid calls yet.
- **LLM disk cache:** render calls are cached by the store's spec key (model, format hash, input hash) rather than by a separate cache layer.

## D-024 · 2026-11-28 · PRDBench cannot supply tasks; pilot tasks come through the `repo` source (your call)
- **Issue:** The M2 spike checked the public PRDBench release (`github.com/AGI-Eval-Official/PRDBench` at `050bbcb`, and the Hugging Face copy). Each of the 50 tasks ships a PRD and an evaluation plan but **no reference implementation**. About two thirds of the criteria are shell or file comparisons whose expected output is a sentence scored by an LLM judge. The pytest files that exist import module names from the withheld code, and at least one is a placeholder (`assert True == True`). The README says MIT, but there is no LICENSE file.
- **Decision:** `sources/prdbench.py` exists and refuses with this reason. Pilot tasks are sourced through the `repo` adapter, as PLAN.md M2 prescribes for this outcome. `prdbench:NNN` ids in SPEC §4's example configs are now stale; I left them, pending your choice of tasks.
- **Rationale:** A task needs a reference and a deterministic test suite. PRDBench has neither in public.
- **Needs you:** five repos (or the criteria for picking them): small CLI or file-processing tools, permissive license, 15+ mostly black-box tests that run offline on the wheelhouse. Writing five small original tasks in the toy task's style is the alternative; it removes contamination risk but costs authoring time.

## D-025 · 2026-11-28 · M2 started before M1's live-model exit criterion
- **Issue:** CLAUDE.md says to finish a milestone's exit criteria before the next. M1 still needs one build by a live model, which needs an API key.
- **Decision:** M2 was built on your instruction ("Start M2"). M1 stays unchecked.
- **Rationale:** Nothing in M2 depends on the live build; both wait on the same key.

## D-026 · 2026-11-28 · Ingest details
- **Pinned commits:** the `repo` source takes a full 40-character SHA, never a branch or tag.
- **No repo code runs on the host.** Ingest fetches and copies files only. The reference is checked against its own hidden tests in the no-network container (`hippo ingest` does this by default; `--no-validate` skips it), and the result is stored as `reference_passes` in `task.yaml`.
- **Layout:** one hidden directory becomes `tests/` itself; several hidden paths keep their repo-relative paths under `tests/`. Symlinks are not copied.
- **`test_cmd` placeholders:** `{workspace}` joins `{tests_dir}` and `{junit}`, for suites that must run from the project root.
- **Test ids** are `file.py::test` or `file.py::Class::test`, read from the test files with `ast` (nothing is executed). Parametrized cases fold into one id, and the worst outcome wins. Two test files with the same name fail ingest, since their ids would collide.
- **White-box tagging** is per file: a test file that imports one of the reference's own top-level modules is listed in `task.yaml` under `whitebox_tests`. Reporting them separately is M6 work.
- **Task directories** are written directly under `tasks/<id>/`, as SPEC §3.1 lays out, not through the content-addressed store. Extraction drafts do go through the store (`artifacts/extract/<key>/`).

## D-027 · 2026-11-28 · Extract details the spec left open
- **Agent tools:** besides the three read-only tools, the extractor records its work through `set_goals`, `add_facts`, `remove_facts` and `finish`. `finish` runs the checks and hands failures back, so the agent fixes coverage gaps itself. The agent proposes candidates with `goal_implied_candidate`; it can't set `goal_implied`.
- **Two reviewers:** SPEC §3.2 allows two people, or one person plus a judge model. The review table has `r1` and `r2` columns. If a judge is configured it fills `r1` and that verdict can't be edited; a person fills `r2`. With no judge, two people fill both. A fact is goal-implied only on two `yes` verdicts. Both verdicts are written to `goal_implied_review.json`.
- **Judge independence:** the judge must use a different provider than the extractor (my reading of "a different model family"). It sees goal and fact statements only, one item per call.
- **Interface surface check:** whether an `interface` fact describes behavior is a judgement, so the judge makes it. A `behavior` verdict blocks approval until the fact is reworded or recategorised. Interface facts with no verdict (no judge, or edited after judging) need a ticked confirmation box in the review file.
- **Candidates count as goal-implied for the straddle check** before review, since any of them might be agreed.
- **`interface.md`** is generated at approval as a bullet list of the `interface` facts' statements.
- **Fact-to-goal linkage** fails approval rather than only flagging, because a task with an unlinked fact doesn't load.
- **Experiments refuse unapproved tasks:** `repo:<id>` resolves only when `facts_approved` is true.
- **Cost:** `hippo extract` has `--estimate`, a per-task cap (`max_cost_usd`, agent plus judge) and the same 40% placeholder for the expected figure.
- **Mock:** `extract:<task dir>` replays a hand-written inventory through the agent's tools; `verdict:yes|no` is a fixed judge.

## D-028 · 2026-11-28 · M3–M11 built in parallel, ahead of the live exit criteria
- **Issue:** CLAUDE.md says one milestone at a time, each exit criterion met before the next. Your instruction was to complete and push every milestone with agents working in parallel. Several exit criteria need a live model, a person, or a paid run (M1's live build, M2's and M8's review gates, the M7 and M10 pilots, M11's run).
- **Decision:** every milestone's code is built and tested against the mock provider, in parallel work streams with disjoint files, then merged. A milestone's box in CLAUDE.md is ticked only when its exit criterion was actually met; the rest say "built, not yet run live".
- **Rationale:** the stages depend on each other only through a few shared models (the experiment config, the grade row, the scenario manifest, the change-request layout), which were fixed first. Nothing paid is run without you.

## D-029 · 2026-11-28 · Five original pilot tasks (your call)
- **Issue:** D-024 left the pilot's task source open: real repos you name, or original tasks. You haven't chosen, and the pilot configs need tasks to point at.
- **Decision:** five hand-written tasks in `pilot_tasks/` (`ledgerly`, `slotbook`, `logsift`, `stockroom`, `pollbox`), in the toy task's style but larger, each with a reference, hidden tests, a scripted partial build and one change request. Experiments reference them as `path:pilot_tasks/<id>`.
- **Rationale:** original tasks can't have been memorized, so they need no obfuscation or probe to be trusted. The `repo` adapter stays for real repos.
- **Needs you:** these were written by a model, including which facts count as goal-implied. SPEC §3.2 wants two independent reviewers for that. Read each task's `goals.json` and `facts.jsonl` before trusting pilot numbers.

## D-030 · 2026-11-28 · Config additions beyond SPEC §4
- `profiles: [standard, tight]` selects budget profiles; `tight` holds the calibration fraction, an optional fixed turn count, and its own seed count.
- `clarify` accepts SPEC's bare boolean or a block with `max_questions` and the stakeholder model.
- `fidelity`, `trajectory` and `rubric` are off by default, so a minimal config runs only the standard build. The pilot configs turn them on.
- `conditions` is `clean` and/or `hippo`; the ingredient track's `hippo_L1` is written as `conditions: [hippo]` with `levels: [L1]`.
- Stage commands live in `src/hippo/commands/<name>.py` and mock-model modes in `src/hippo/llm/mocks/<kind>.py`, so stages can be added without editing shared files.
- `STANDARDS.md` is the checklist a recurring review pass applies (security, cost, measurement integrity, code quality, dependencies, direction).

## D-031 · 2026-11-28 · Review cleanup: the few changes that are not pure refactors
- **Writer guidance.** The `hippo` writer is given each format's `outline.md` only. `render_prompt.md` is written for the renderer ("rewrite the skeleton below", "do not add requirements") and does not fit a writer with no skeleton. The written-spec key changes with it, so earlier written specs are not reused. `write/system.md` is untouched. This closes the open item below.
- **Directive outcomes.** One rule, in `degrade/directive_tests.py::directive_outcome`: passing both test sets, or having an empty set, is `neither`. The scenario check used to let an empty set count as passed.
- **Extraction failures.** A provider or transport error during `hippo extract` now propagates, as it does in the `bare` builder, so the store keeps no artifact and the run is retried. `error` is left for a refusal.
- **Trajectory unpacking.** Snapshots are unpacked by reading blobs (`git ls-tree` and `cat-file`), not `git archive`, which honours an in-tree `export-ignore` and would let a build hide files from its own trajectory.
- **HiPPO report.** It no longer repeats the clean-condition leaderboard; the main report owns it.
- **`task_dir`.** The `prdbench:` branch is gone: the source refuses every ingest (D-024), so no such task can exist. The adapter and the `hippo ingest prdbench` path stay.

---

## Open, not yet decided
- Nothing at the moment.
