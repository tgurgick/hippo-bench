"""Mock experiment judge. Model id ``judge:<fidelity arg>|<rubric arg>``.

An experiment config names one judge, and the pipeline asks it three kinds of question:
fidelity verdicts on a rendered spec, rubric verdicts on a build, and the drift check.
This mode routes each request to the stage's own mock: a request that opens with
``<spec>`` goes to ``fidelity:<fidelity arg>``, anything else to ``rubric:<rubric arg>``
(whose reply also answers the drift judge).
Example: ``judge:literal|met``.
"""

from __future__ import annotations

from typing import Any

from hippo.llm.base import LLMResponse
from hippo.llm.mocks import fidelity, rubric


def respond(
    arg: str, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None
) -> LLMResponse:
    fidelity_arg, sep, rubric_arg = arg.partition("|")
    if not sep or not fidelity_arg or not rubric_arg:
        raise ValueError(
            f"mock model 'judge:{arg}' is not understood; use "
            "'judge:<fidelity arg>|<rubric arg>', for example 'judge:literal|met'"
        )
    text = str(messages[-1]["content"])
    if text.startswith("<spec>"):
        return fidelity.respond(fidelity_arg, system, messages, tools)
    return rubric.respond(rubric_arg, system, messages, tools)
