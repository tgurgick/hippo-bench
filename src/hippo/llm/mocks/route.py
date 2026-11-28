"""Mock for a model that plays several parts in one experiment. Model id
``route:<part>=<arg>[,<part>=<arg>...]``, for example
``route:fidelity=literal,rubric=met,specscore=comply_flagged,tagger=absent``.

An experiment config names one judge and one renderer, and the pipeline asks each of
them several kinds of question. This mode looks at the system prompt of a request and
hands it to that stage's own mock with the argument given for it:

* ``fidelity``: the fidelity judge (``fidelity:<arg>``)
* ``specscore``: the spec-score judge (``specscore:<arg>``)
* ``tagger``: the ingredient tagging judge (``tagger:<arg>``)
* ``rubric``: the rubric and drift judges (``rubric:<arg>``)
* ``ablate``: the ablation rewriter (``ablate:<arg>``)

A render request (one that carries a ``<skeleton>``) needs no part: the skeleton is
echoed, as the plain mock renderer does. A request for a part the id does not name is
an error that names the part.
"""

from __future__ import annotations

import re
from typing import Any

from hippo.llm.base import LLMResponse
from hippo.llm.mock import make_response
from hippo.llm.mocks import ablate, fidelity, rubric, specscore, tagger

STAGES = {
    "ablate": ablate,
    "tagger": tagger,
    "fidelity": fidelity,
    "rubric": rubric,
    "specscore": specscore,
}


def _part(system: str) -> str | None:
    from hippo.grade import drift
    from hippo.grade import rubric as rubric_stage
    from hippo.ingredients.ablate import ABLATE_PROMPT
    from hippo.ingredients.tagger import JUDGE_PROMPT as TAGGER_PROMPT
    from hippo.specscore.judge import PROMPTS
    from hippo.verify.judge import JUDGE_PROMPT as FIDELITY_PROMPT

    known = {
        ABLATE_PROMPT: "ablate",
        TAGGER_PROMPT: "tagger",
        FIDELITY_PROMPT: "fidelity",
        rubric_stage.PROMPT: "rubric",
        drift.PROMPT: "rubric",
        **dict.fromkeys(PROMPTS.values(), "specscore"),
    }
    return known.get(system.strip())


def respond(
    arg: str, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None
) -> LLMResponse:
    parts = dict(p.partition("=")[::2] for p in arg.split(",") if p)
    part = _part(system)
    if part is None:
        text = str(messages[-1]["content"])
        m = re.search(r"<skeleton>\n?(.*?)\n?</skeleton>", text, re.S)
        if m is None:
            raise ValueError(f"mock model 'route:{arg}' got a request it cannot place")
        return make_response(text, m.group(1), [], "end_turn")
    if part not in parts:
        raise ValueError(f"mock model 'route:{arg}' was asked for '{part}'; add '{part}=<arg>'")
    return STAGES[part].respond(parts[part], system, messages, tools)
