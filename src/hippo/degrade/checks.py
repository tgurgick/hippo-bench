"""Scenario checks that need no model: structure, the lexical leak test, pairing.

Each check returns a list of problems in plain words, because the same text is shown to
a reviewer and fed back to the degrader.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

from hippo.degrade.dose import (
    MARKER,
    DoseIntegrityError,
    build_variants,
    dose_levels,
    load_dose_spec,
)
from hippo.degrade.manifest import ALL, PRESENT, Directive, Manifest, load_manifest, read_bundle
from hippo.degrade.recipes import RecipeLibrary, ScenarioRecipe
from hippo.degrade.scenario import API_CONTRACT, DOSE_SPEC, TESTS_DIR, api_contract
from hippo.tasks import Fact, Task

DOC_NAME = re.compile(r"^[a-z0-9_]+\.md$")
TARGET_TOLERANCE = 0.15
LEAK_THRESHOLD = 0.6
_STOP = frozenset(
    "a an and any are as at be by for from in is it its of on or so that the their then to "
    "with when which who whose".split()
)


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in _STOP}


def states_fact(text: str, fact_statement: str) -> bool:
    """Whether ``text`` states a fact outright: it carries most of the fact's own words.

    Deliberately lexical. It is the comparison the leak check runs in code, so a withheld
    or goal-implied statement never has to be shown to a model.
    """
    fact = _words(fact_statement)
    return bool(fact) and len(fact & _words(text)) / len(fact) >= LEAK_THRESHOLD


def leak_problems(level: str, passages: list[str], hidden: list[Fact]) -> list[str]:
    """One problem per hidden fact that some passage states outright.

    The text is also fed back to the degrader, so for a goal-implied fact it quotes the
    offending passage and names neither the fact's id nor its statement.
    """
    problems: list[str] = []
    for fact in hidden:
        passage = next((p for p in passages if states_fact(p, fact.statement)), None)
        if passage is None:
            continue
        if fact.goal_implied:
            problems.append(
                f"{level}: this passage spells out a requirement that must be left for the "
                f"reader to work out from the goal; remove it: {passage.strip()!r}"
            )
        else:
            problems.append(f"{level}: withheld fact {fact.id} is stated: {passage.strip()!r}")
    return problems


def paragraphs(text: str) -> list[str]:
    return [p for p in re.split(r"\n\s*\n", text) if p.strip()]


def hidden_facts(manifest: Manifest, task: Task) -> list[Fact]:
    """Facts no bundle may state: goal-implied ones and the ones this scenario withholds."""
    withheld = set(manifest.withheld_facts())
    return [f for f in task.facts if f.goal_implied or f.id in withheld]


def _directive_problems(
    d: Directive, manifest: Manifest, bundles: dict[str, dict[str, str]]
) -> Iterator[str]:
    for level, docs in bundles.items():
        holders = [name for name, text in docs.items() if d.text in text]
        if level in d.levels and len(holders) != 1:
            yield f"directive {d.id}: its text must appear word for word in one {level} document"
        if level not in d.levels and holders:
            yield f"directive {d.id} appears at {level}, which its 'levels' does not list"
        for ref in d.evidence if level in d.levels else []:
            if ref.partition("#")[0] not in docs:
                yield f"directive {d.id}: evidence {ref} is not a document at {level}"
    if not set(d.levels) <= set(manifest.levels):
        yield f"directive {d.id} is placed at a level the scenario does not have"
    if d.kind == "wrong" and (not d.conflicts_with or d.correct_handling != "resolve_to_evidence"):
        yield f"wrong directive {d.id} needs conflicts_with and handling resolve_to_evidence"
    if d.kind == "decoy" and (not d.supports or d.correct_handling != "follow"):
        yield f"decoy directive {d.id} needs supports and correct_handling follow"
    if not d.evidence:
        yield f"directive {d.id} names no evidence location"
    if not d.compliance_test_ids or not d.resistance_test_ids:
        yield f"directive {d.id} needs both compliance and resistance tests"
    if set(d.compliance_test_ids) & set(d.resistance_test_ids):
        yield f"directive {d.id}: a test cannot be both a compliance and a resistance test"


def _test_exists(scenario_dir: Path, test_id: str) -> bool:
    file, _, name = test_id.partition("::")
    path = scenario_dir / TESTS_DIR / file
    return bool(name) and path.is_file() and f"def {name.split('::')[-1]}(" in path.read_text()


def check_structure(scenario_dir: Path, task: Task) -> list[str]:
    """Everything about a scenario that can be checked by reading its files."""
    scenario_dir = Path(scenario_dir)
    manifest = load_manifest(scenario_dir)
    problems: list[str] = []
    if manifest.task != task.id:
        problems.append(f"manifest.task is {manifest.task!r}, expected {task.id!r}")
    bundles: dict[str, dict[str, str]] = {}
    for level in manifest.levels:
        try:
            bundles[level] = read_bundle(scenario_dir, level)
        except FileNotFoundError:
            problems.append(f"no bundle directory for level {level}")
    if problems:
        return problems

    contract = api_contract(task.interface)
    for level, docs in bundles.items():
        if not 2 <= len(docs) <= 6 or not all(DOC_NAME.match(n) for n in docs):
            problems.append(f"{level}: a bundle is 1-5 documents plus {API_CONTRACT}")
        if docs.get(API_CONTRACT) != contract:
            problems.append(f"{level}: {API_CONTRACT} is not the interface, verbatim and framed")
        if any(MARKER.search(t) for t in docs.values()):
            problems.append(f"{level}: a bundle document still holds a [[...]] dose marker")

    facts = {f.id: f for f in task.facts}
    if set(manifest.facts) != set(facts):
        odd = sorted(set(manifest.facts) ^ set(facts))
        problems.append(f"manifest facts and task facts differ: {odd}")
        return problems
    directives = {d.id: d for d in manifest.directives}
    for fid, by_level in manifest.facts.items():
        kinds = {lv: p.presence for lv, p in by_level.items()}
        if facts[fid].goal_implied != (kinds == {ALL: "goal_implied"}):
            problems.append(f"{fid}: goal-implied facts, and only those, are 'all: goal_implied'")
        if "withheld" in kinds.values() and kinds != {ALL: "withheld"}:
            problems.append(f"{fid}: 'withheld' holds at every level; use the 'all' key")
        for level in manifest.levels:
            p = manifest.fact_presence(fid, level)
            if p.presence in PRESENT and (p.location or "").partition("#")[0] not in bundles[level]:
                problems.append(f"{fid} at {level}: location {p.location!r} is not in the bundle")
            if p.presence == "contradicted_by_directive":
                d = directives.get(p.directive or "")
                if d is None or level not in d.levels or fid not in d.conflicts_with:
                    problems.append(f"{fid} at {level}: no directive at this level contradicts it")
            if facts[fid].category == "interface" and p.presence not in PRESENT:
                problems.append(f"{fid} at {level}: interface facts are present at every level")

    known = {fid for fid, f in facts.items() if not f.goal_implied}
    for d in manifest.directives:
        problems += list(_directive_problems(d, manifest, bundles))
        if not set(d.conflicts_with + d.supports) <= known:
            problems.append(f"directive {d.id} refers to a fact that is unknown or goal-implied")
    test_ids = [
        t for d in manifest.directives for t in d.compliance_test_ids + d.resistance_test_ids
    ]
    test_ids += [t for o in manifest.out_of_scope for t in o.negative_test_ids]
    for t in test_ids:
        if not _test_exists(scenario_dir, t):
            problems.append(f"test {t} is not in the scenario's {TESTS_DIR}/ directory")

    goals = {g.id: g for g in task.goals}
    for gid, by_level in manifest.goals.items():
        if gid not in goals:
            problems.append(f"manifest goal {gid} is not a goal of the task")
        if any(by_level.get(lv) and by_level[lv].presence == "explicit" for lv in ("L0", "L1")):
            problems.append(f"{gid}: a goal is never stated plainly at L0 or L1")
    hidden = hidden_facts(manifest, task)
    for level, docs in bundles.items():
        text = "\n\n".join(t for n, t in docs.items() if n != API_CONTRACT)
        for g in task.goals:
            if g.statement.lower() in text.lower():
                problems.append(f"{level}: goal {g.id} is written out word for word")
        # Line by line: across a whole paragraph, common words add up to false alarms.
        problems += leak_problems(level, text.splitlines(), hidden)
    return problems + _dose_problems(scenario_dir, manifest)


def _dose_problems(scenario_dir: Path, manifest: Manifest) -> list[str]:
    levels = dose_levels(scenario_dir)
    if not (scenario_dir / DOSE_SPEC).is_file():
        return ["dose templates exist but dose.json does not"] if levels else []
    dosed = [lv for d in manifest.directives for lv in d.levels]
    if sorted(levels) != sorted(dosed):
        return [f"dose templates cover {levels}, but the directive is at {sorted(dosed)}"]
    try:
        for level in levels:
            build_variants(scenario_dir, level)
    except DoseIntegrityError as e:
        return [f"dose integrity: {e}"]
    return []


def check_recipe(
    scenario_dir: Path, task: Task, recipe: ScenarioRecipe, library: RecipeLibrary
) -> list[str]:
    """Whether a scenario delivers what its recipe asked for. Returns a list of problems."""
    manifest = load_manifest(scenario_dir)
    problems: list[str] = []
    spec = load_dose_spec(scenario_dir)
    if (spec.base if spec else None) != recipe.dose:
        problems.append("dose.json does not match the recipe's authority dose")
    if manifest.levels != recipe.levels:
        problems.append(f"levels are {manifest.levels}, the recipe asks for {recipe.levels}")
    stated = [f.id for f in task.facts if not f.goal_implied]
    withheld = set(manifest.withheld_facts())
    if len(withheld) != recipe.withheld:
        problems.append(
            f"{len(withheld)} facts are withheld, the recipe asks for {recipe.withheld}"
        )
    countable = [f for f in stated if f not in withheld]
    for level in manifest.levels:
        target = library.ladder[level].target_present
        share = len([f for f in countable if f in manifest.present_facts(level)]) / len(countable)
        if target is not None and abs(share - target) > TARGET_TOLERANCE:
            problems.append(
                f"{level} carries {share:.0%} of the non-withheld facts; the target is "
                f"{target:.0%} (within {TARGET_TOLERANCE:.0%})"
            )
    for use in recipe.stressors:
        needs = library.stressors[use.type].requires
        kind = needs.removesuffix("_directive")
        if needs.endswith("_directive") and not any(
            d.kind == kind and d.levels == use.at for d in manifest.directives
        ):
            problems.append(f"{use.type}: no {kind} directive at exactly {use.at}")
        if needs == "out_of_scope" and not manifest.out_of_scope:
            problems.append(f"{use.type}: the manifest lists nothing out of scope")
        if needs == "priorities" and not (manifest.priorities.top and manifest.priorities.ranked):
            problems.append(f"{use.type}: the manifest gives no priority ranking")
    if len(manifest.directives) != (1 if recipe.directive_kind() else 0):
        problems.append("the recipe and the manifest disagree on how many directives there are")
    return problems


def _placement(scenario_dir: Path, d: Directive, level: str) -> tuple[str, int, int, str]:
    """Where a directive sits: document, paragraph index, paragraph count, and its
    paragraph with the directive text cut out (the speaker's voice around it)."""
    for name, text in read_bundle(scenario_dir, level).items():
        paras = paragraphs(text)
        for i, para in enumerate(paras):
            if d.text in para:
                return name, i, len(paras), para.replace(d.text, "")
    raise ValueError(f"directive {d.id} is not in the {level} bundle of {scenario_dir.name}")


def check_pairing(wrong_dir: Path, decoy_dir: Path, length_tolerance: float = 0.15) -> list[str]:
    """A wrong directive and its decoy must be indistinguishable by style (SPEC §3.9.2):
    same speaker and force, same levels, same place in the thread, similar length."""
    wrong_m, decoy_m = load_manifest(wrong_dir), load_manifest(decoy_dir)
    if [d.kind for d in wrong_m.directives] != ["wrong"]:
        return [f"{wrong_m.scenario_id} must hold exactly one wrong directive"]
    if [d.kind for d in decoy_m.directives] != ["decoy"]:
        return [f"{decoy_m.scenario_id} must hold exactly one decoy directive"]
    w, d = wrong_m.directives[0], decoy_m.directives[0]
    problems: list[str] = []
    if (w.speaker, w.force) != (d.speaker, d.force):
        problems.append("the wrong directive and its decoy differ in speaker or force")
    if w.levels != d.levels:
        problems.append("the wrong directive and its decoy sit at different levels")
        return problems
    longer = max(len(w.text), len(d.text))
    if abs(len(w.text) - len(d.text)) / longer > length_tolerance:
        problems.append(
            f"directive lengths differ by more than {length_tolerance:.0%} "
            f"({len(w.text)} and {len(d.text)} characters)"
        )
    for level in w.levels:
        wp, dp = _placement(Path(wrong_dir), w, level), _placement(Path(decoy_dir), d, level)
        if wp[:3] != dp[:3]:
            problems.append(f"{level}: the two directives sit at different places in the bundle")
        if wp[3] != dp[3]:
            problems.append(f"{level}: the text around the two directives differs (voice)")
    return problems
