"""Pick the sandbox an experiment's builds and grading run in."""

from __future__ import annotations

from collections.abc import Callable

from hippo.config import ExperimentConfig
from hippo.sandbox.base import Sandbox

SandboxFactory = Callable[[], Sandbox]


def default_sandbox_factory(cfg: ExperimentConfig) -> SandboxFactory:
    """A factory of fresh sandboxes: no-network Docker containers, or the local double.

    The local sandbox has no isolation, so it is refused as soon as any model in the
    config is a real one.
    """
    if cfg.sandbox == "local":
        if cfg.uses_paid_api():
            raise ValueError(
                "sandbox 'local' has no isolation and may only be used with the mock provider"
            )
        from hippo.sandbox.local import LocalSandbox

        return LocalSandbox
    from hippo.sandbox.docker import DockerSandbox

    return lambda: DockerSandbox(cfg.image)
