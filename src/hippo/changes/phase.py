"""What a builder is given for the change-request phase (SPEC §3.12).

The builder sees the CR's text and its turn limit, in the same words for every format,
and nothing else: not the CR's facts, tests or reference overlay.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from hippo.changes.model import ChangeRequest
from hippo.config import Budget
from hippo.store import hash_text

MESSAGE_TEMPLATE = (Path(__file__).parent / "cr_message.md").read_text().strip()
MESSAGE_HASH = hash_text(MESSAGE_TEMPLATE)
CR_DIR = "change_request"


@dataclass(frozen=True)
class CRPhase:
    id: str
    text: str
    budget: Budget

    def message(self) -> str:
        """The user message that opens the phase. CR text may hold braces, so no ``format``."""
        return MESSAGE_TEMPLATE.replace("{max_turns}", str(self.budget.max_turns)).replace(
            "{text}", self.text.strip()
        )


def cr_phase(cr: ChangeRequest, budget: Budget) -> CRPhase:
    return CRPhase(id=cr.id, text=cr.text, budget=budget)
