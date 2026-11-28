from pathlib import Path

import pytest

from hippo.config import ExperimentConfig
from hippo.tasks import Task, load_task

REPO = Path(__file__).resolve().parents[1]
TOY = REPO / "tests" / "fixtures" / "toy_task"


@pytest.fixture
def toy() -> Task:
    return load_task(TOY)


@pytest.fixture
def toy_config() -> ExperimentConfig:
    """The toy experiment on the local (fake) sandbox with the mock provider."""
    return ExperimentConfig.model_validate(
        {
            "name": "toy-unit",
            "tasks": [f"path:{TOY}"],
            "formats": ["raw_facts", "classic_prd"],
            "renderer": {"provider": "mock", "model": "mock-echo"},
            "builders": [
                {"name": "bare", "provider": "mock", "model": f"script:{TOY / 'reference'}"},
                {
                    "name": "bare",
                    "provider": "mock",
                    "model": f"script:{TOY / 'mock_builds' / 'partial'}",
                },
            ],
            "seeds": 1,
            "budget": {"max_turns": 10},
            "max_cost_usd": 1,
            "snapshot_every_turns": 1,
            "sandbox": "local",
            "formats_dir": str(REPO / "formats"),
        }
    )
