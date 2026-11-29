"""Pick the sandbox an experiment's builds and grading run in."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from hippo.config import ExperimentConfig
from hippo.sandbox.base import Sandbox

if TYPE_CHECKING:
    from hippo.tasks import Task

SandboxFactory = Callable[[], Sandbox]


def refuse_local_for_repo_task(sandbox: str, task: Task) -> None:
    """Fetched code never runs on this machine.

    The local sandbox executes the reference, the hidden tests and the build on the host.
    That is for hand-written fixtures only. Every entry point that executes a task's code
    calls this first: ``hippo run``, ``hippo build`` and ``hippo grade``.
    """
    if sandbox == "local" and task.meta is not None and task.meta.repo_url:
        raise ValueError(
            f"{task.id} was ingested from a repository; sandbox 'local' would run its code "
            "on this machine. Use sandbox: docker."
        )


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
