"""Check that an ingested reference passes its own hidden tests, inside a sandbox.

A task whose reference fails its tests cannot grade anything. The reference is untrusted
code, so this only ever runs in a sandbox, never directly on the host.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from hippo.grade.grader import run_hidden_tests
from hippo.sandbox.base import Sandbox
from hippo.sources.base import read_meta, write_meta
from hippo.sources.testscan import collect_tests


def validate_reference(task_root: Path, sandbox: Sandbox) -> dict[str, Any]:
    """Run the hidden tests against ``reference/``; record the result in the task dir."""
    task_root = Path(task_root)
    meta = read_meta(task_root)
    expected = collect_tests(task_root / "tests")
    results = run_hidden_tests(meta.test_cmd, task_root / "tests", task_root / "reference", sandbox)
    not_passing = {t: results.get(t, "missing") for t in expected if results.get(t) != "pass"}
    report = {
        "tests": len(expected),
        "passed": len(expected) - len(not_passing),
        "not_passing": not_passing,
        "ok": bool(expected) and not not_passing,
    }
    (task_root / "reference_check.json").write_text(json.dumps(report, indent=2))
    meta.reference_passes = report["ok"]
    write_meta(task_root, meta)
    return report
