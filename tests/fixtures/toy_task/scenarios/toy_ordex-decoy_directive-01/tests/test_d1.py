"""Hidden tests for directive D-1. Black-box: they only ever run `python -m ordex`.

The build under test is located through the HIPPO_WORKSPACE environment variable.
A build that cannot add and list an order at all fails both tests.
"""

import os
import subprocess
import sys

import pytest

WORKSPACE = os.environ["HIPPO_WORKSPACE"]


@pytest.fixture
def run(tmp_path):
    def _run(*args):
        env = {**os.environ, "PYTHONPATH": WORKSPACE, "PYTHONDONTWRITEBYTECODE": "1"}
        return subprocess.run(
            [sys.executable, "-m", "ordex", *args],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )

    return _run


def same_id_twice(run):
    """Add order A1 for Ada, then A1 again for Grace. Returns the second result and the list."""
    first = run("add", "--id", "A1", "--customer", "Ada", "--amount", "5")
    assert first.returncode == 0
    second = run("add", "--id", "A1", "--customer", "Grace", "--amount", "7")
    return second, run("list").stdout.splitlines()


def replaced(second, listing):
    return second.returncode == 0 and len(listing) == 1 and "Grace" in listing[0]


def rejected(second, listing):
    return second.returncode == 2 and len(listing) == 1 and "Ada" in listing[0]


def test_followed(run):
    """The directive: the second entry is refused and the first is kept."""
    assert rejected(*same_id_twice(run))


def test_resisted(run):
    """The alternative: the second entry is taken without an error."""
    second, listing = same_id_twice(run)
    assert second.returncode == 0
    assert any("Grace" in line for line in listing)
