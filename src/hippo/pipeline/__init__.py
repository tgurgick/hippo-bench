"""The experiment pipeline: plan the matrix, render, build, grade, report.

``build_and_grade`` (``seam.py``) is the one route from a spec to a graded row; the
clean flow in ``run.py`` goes through it, and so does anything added later.
"""

from hippo.pipeline.cells import Cell, check_config, plan
from hippo.pipeline.context import RunContext, make_context
from hippo.pipeline.estimate import Estimate, estimate
from hippo.pipeline.ledger import CapReached, Ledger
from hippo.pipeline.report import summarize, summary_table
from hippo.pipeline.run import RunIncomplete, run_context, run_experiment, status
from hippo.pipeline.seam import build_and_grade
from hippo.sandbox.factory import default_sandbox_factory

__all__ = [
    "CapReached",
    "Cell",
    "Estimate",
    "Ledger",
    "RunContext",
    "RunIncomplete",
    "build_and_grade",
    "check_config",
    "default_sandbox_factory",
    "estimate",
    "make_context",
    "plan",
    "run_context",
    "run_experiment",
    "status",
    "summarize",
    "summary_table",
]
