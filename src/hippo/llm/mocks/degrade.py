"""Mock degrader: ``degrade:<scenario dir>`` replays a scenario directory as a reply.

It sends back what a degrader would have had to write to produce that directory: the
manifest without the parts code fills in, the bundle documents (as dose templates where
those exist) and the tests. Stateless, so every attempt gets the same reply.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from hippo.degrade.dose import load_dose_spec
from hippo.degrade.manifest import ALL, load_manifest, read_bundle
from hippo.degrade.scenario import API_CONTRACT, DOSE_DIR, TESTS_DIR
from hippo.llm.base import LLMResponse
from hippo.llm.mock import make_response


def respond(
    arg: str, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None
) -> LLMResponse:
    root = Path(arg)
    manifest = load_manifest(root)
    raw = manifest.model_dump(mode="json", by_alias=True, exclude={"scenario_id", "task", "levels"})
    # A real degrader never hears of goal-implied facts, so the replay leaves them out.
    raw["facts"] = {
        fid: by_level
        for fid, by_level in raw["facts"].items()
        if by_level.get(ALL, {}).get("presence") != "goal_implied"
    }
    bundles: dict[str, dict[str, str]] = {}
    for level in manifest.levels:
        docs = {n: t for n, t in read_bundle(root, level).items() if n != API_CONTRACT}
        templates = root / DOSE_DIR / level
        if templates.is_dir():
            docs.update({p.name: p.read_text() for p in sorted(templates.iterdir())})
        bundles[level] = docs
    tests_dir = root / TESTS_DIR
    tests = {p.name: p.read_text() for p in sorted(tests_dir.glob("*.py"))}
    spec = load_dose_spec(root)
    names = {s: slots["name"] for s, slots in spec.speakers.items()} if spec else {}
    reply = {"manifest": raw, "bundles": bundles, "tests": tests, "names": names}
    return make_response(str(messages), json.dumps(reply), [], "end_turn")
