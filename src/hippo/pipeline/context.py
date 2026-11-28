"""What every stage of one experiment run shares: config, store, ledger, clients, sandboxes."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field

from hippo.builders.proxy import DEFAULT_UPSTREAM
from hippo.config import ExperimentConfig
from hippo.llm.base import LLMClient, get_client
from hippo.pipeline.ledger import Ledger
from hippo.sandbox.base import Sandbox
from hippo.sandbox.factory import SandboxFactory, default_sandbox_factory
from hippo.store import Store

LLMFactory = Callable[[str], LLMClient]
ProxySandboxFactory = Callable[[int], Sandbox]  # host proxy port -> build sandbox


@dataclass
class RunContext:
    """One run of one experiment pass. Safe to share between worker threads.

    ``client(provider)`` returns the provider's one shared client. ``sandbox_factory``
    makes a fresh no-network sandbox for a ``bare`` build or any grading step;
    ``claude_code_sandbox`` makes the one sandbox kind that can reach the host proxy.
    ``contaminated`` holds the contamination-probe flag of each probed task, by task id.
    """

    cfg: ExperimentConfig
    store: Store
    ledger: Ledger
    pass_label: str
    sandbox_factory: SandboxFactory
    claude_code_sandbox: ProxySandboxFactory
    llm_factory: LLMFactory = get_client
    echo: Callable[[str], None] = print
    upstream_url: str = DEFAULT_UPSTREAM
    contaminated: dict[str, bool] = field(default_factory=dict)
    _clients: dict[str, LLMClient] = field(default_factory=dict, repr=False)
    _locks: dict[tuple[str, str], threading.Lock] = field(default_factory=dict, repr=False)
    _guard: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def client(self, provider: str) -> LLMClient:
        with self._guard:
            if provider not in self._clients:
                self._clients[provider] = self.llm_factory(provider)
            return self._clients[provider]

    def lock(self, stage: str, key: str) -> threading.Lock:
        """The lock for one artifact key, so no two workers produce the same artifact."""
        with self._guard:
            return self._locks.setdefault((stage, key), threading.Lock())

    @contextmanager
    def sandbox(self) -> Iterator[Sandbox]:
        """A fresh sandbox, closed on the way out."""
        sandbox = self.sandbox_factory()
        try:
            yield sandbox
        finally:
            sandbox.close()


def _docker_proxy_sandbox(port: int) -> Sandbox:
    from hippo.builders.claude_code import CLAUDE_CODE_IMAGE
    from hippo.sandbox.docker import DockerSandbox

    return DockerSandbox(CLAUDE_CODE_IMAGE, proxy_port=port)


def make_context(
    cfg: ExperimentConfig,
    store: Store,
    *,
    pass_label: str = "main",
    llm_factory: LLMFactory = get_client,
    sandbox_factory: SandboxFactory | None = None,
    claude_code_sandbox: ProxySandboxFactory | None = None,
    upstream_url: str = DEFAULT_UPSTREAM,
    echo: Callable[[str], None] = print,
) -> RunContext:
    """Build the context for one pass. The ledger starts from what the pass already spent."""
    return RunContext(
        cfg=cfg,
        store=store,
        ledger=Ledger.open(store, cfg.name, pass_label, cfg.max_cost_usd),
        pass_label=pass_label,
        sandbox_factory=sandbox_factory or default_sandbox_factory(cfg),
        claude_code_sandbox=claude_code_sandbox or _docker_proxy_sandbox,
        llm_factory=llm_factory,
        echo=echo,
        upstream_url=upstream_url,
    )
