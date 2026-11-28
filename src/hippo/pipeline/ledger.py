"""The experiment's spend ledger: one thread-safe count against ``max_cost_usd``.

Every paid call of a run (render, fidelity judge, stakeholder, build, change-request
phase, rubric and drift judges) is charged here. Each charge is also appended to the
store's ``spend`` log with the experiment and pass it belongs to, and a new ledger for
the same experiment and pass starts from that log's total. So a re-run after the cap
was hit does not get a fresh cap.

A paid stage first *holds* the most it could cost. A hold that does not fit under what
is left of the cap is refused, so a build that the cap would clip is never started.
"""

from __future__ import annotations

import fcntl
import json
import math
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from hippo.llm.base import LLMClient, LLMResponse
from hippo.store import Store, check_name

LOG_STAGE = "spend"


class CapReached(RuntimeError):
    """The experiment's spend cap cannot cover the next piece of work. Nothing was stored."""


class PassBusy(RuntimeError):
    """Another process is running this experiment and pass against the same store."""


@contextmanager
def run_lock(store: Store, experiment: str, pass_label: str) -> Iterator[None]:
    """Hold the (experiment, pass) lock file for the life of a run.

    Each process counts spend in its own memory, so two runs of one pass would each be
    allowed the whole cap. The lock is an OS file lock: it goes away with the process,
    so a crashed run never leaves a stale one behind. Open the pass's ledger inside the
    lock (or ``reseed`` it there), so it starts from everything the last holder spent.
    """
    path = store.named_dir("locks") / f"{check_name(experiment)}.{check_name(pass_label)}.lock"
    with path.open("w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            raise PassBusy(
                f"another run of {experiment!r} (pass {pass_label!r}) is using this store "
                f"({path}); wait for it to finish, or use a different --pass-label or --store"
            ) from e
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


class Metered:
    """An LLM client that adds up what its calls cost, so a stage can charge the ledger
    for calls made before it failed: ``finally: held.charge(meter.cost_usd)``."""

    def __init__(self, llm: LLMClient) -> None:
        self._llm = llm
        self.cost_usd = 0.0

    def complete(self, **kwargs: Any) -> LLMResponse:
        response = self._llm.complete(**kwargs)
        self.cost_usd += response.usage.cost_usd
        return response


@dataclass
class Hold:
    """Money set aside for one stage. ``budget_usd`` is what the stage may spend."""

    budget_usd: float
    spent_usd: float = 0.0

    def charge(self, usd: float) -> None:
        self.spent_usd += usd


def logged_spend(store: Store, experiment: str, pass_label: str) -> float:
    """What earlier runs of this experiment and pass already spent, from the spend log."""
    path = store.root / "logs" / f"{LOG_STAGE}.jsonl"
    if not path.exists():
        return 0.0
    total = 0.0
    for line in path.read_text().splitlines():
        if not line.strip():
            continue
        event = json.loads(line)
        if (event.get("experiment"), event.get("pass_label")) == (experiment, pass_label):
            total += float(event.get("cost_usd", 0.0))
    return total


class Ledger:
    def __init__(
        self,
        cap_usd: float,
        *,
        carried_usd: float = 0.0,
        store: Store | None = None,
        experiment: str = "",
        pass_label: str = "",
    ) -> None:
        self.cap_usd = cap_usd
        self.carried_usd = carried_usd  # spent by earlier runs of this experiment and pass
        self._spent = carried_usd
        self._held = 0.0
        self._lock = threading.Lock()
        self._store = store
        self._tags = {"experiment": experiment, "pass_label": pass_label}

    @classmethod
    def open(cls, store: Store, experiment: str, pass_label: str, cap_usd: float) -> Ledger:
        """The ledger for one experiment and pass, seeded with what it has already spent."""
        return cls(
            cap_usd,
            carried_usd=logged_spend(store, experiment, pass_label),
            store=store,
            experiment=experiment,
            pass_label=pass_label,
        )

    @property
    def spent_usd(self) -> float:
        with self._lock:
            return self._spent

    def reseed(self) -> None:
        """Read the pass's earlier spend again. A run calls this once it holds the pass
        lock: a ledger opened before the lock can miss the last charges of the run that
        held it then."""
        if self._store is None:
            return
        with self._lock:
            carried = logged_spend(self._store, self._tags["experiment"], self._tags["pass_label"])
            own = self._spent - self.carried_usd  # this ledger's own charges, already logged
            self.carried_usd = carried - own
            self._spent = carried

    def _charge(self, usd: float, what: dict[str, Any]) -> None:
        # Caller holds the lock, which also keeps log lines whole.
        self._spent += usd
        if usd > 0 and self._store is not None:
            self._store.log(LOG_STAGE, **self._tags, cost_usd=round(usd, 6), **what)

    @contextmanager
    def hold(self, worst_case_usd: float, **what: Any) -> Iterator[Hold]:
        """Set ``worst_case_usd`` aside for one stage, then charge what it really spent.

        Raises ``CapReached`` without starting the stage when the cap is already spent
        or cannot cover the worst case. A stage on a free model holds nothing and gets
        an unlimited budget, but still does not start once the cap is spent. ``what``
        labels the spend-log line.
        """
        with self._lock:
            left = self.cap_usd - self._spent - self._held
            if self._spent >= self.cap_usd or worst_case_usd > left:
                raise CapReached(
                    f"spend cap ${self.cap_usd:,.2f}: ${max(left, 0.0):,.2f} left, "
                    f"${worst_case_usd:,.2f} needed"
                )
            self._held += worst_case_usd
        held = Hold(worst_case_usd if worst_case_usd > 0 else math.inf)
        try:
            yield held
        finally:
            with self._lock:
                self._held -= worst_case_usd
                self._charge(held.spent_usd, what)
