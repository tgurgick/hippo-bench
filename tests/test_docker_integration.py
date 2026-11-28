"""Needs a running Docker daemon and the base image. Skipped by default."""

import pytest

from hippo.grade.grader import grade_workspace
from hippo.sandbox.docker import DockerSandbox

IMAGE = "hippo-bench/python:3.12-v1"

pytestmark = pytest.mark.integration


def test_container_cannot_reach_the_network_or_the_host_repo():
    sandbox = DockerSandbox(IMAGE)
    try:
        net = sandbox.exec(
            "python -c \"import socket; socket.create_connection(('1.1.1.1', 53), 3)\""
        )
        assert net.exit_code != 0
        assert sandbox.exec("ls /workspace").output.strip() == ""
        found = sandbox.exec(
            "find / -xdev \\( -name facts.jsonl -o -name goals.json -o -name manifest.json "
            "-o -name CLAUDE.md -o -name AGENTS.md \\) 2>/dev/null"
        )
        assert found.output.strip() == ""
        assert sandbox.exec("env").output.count("API_KEY") == 0
    finally:
        sandbox.close()


def test_reference_passes_hidden_tests_in_docker(toy):
    sandbox = DockerSandbox(IMAGE)
    try:
        results = grade_workspace(toy, toy.reference_dir, sandbox)
    finally:
        sandbox.close()
    assert results and set(results.values()) == {"pass"}
