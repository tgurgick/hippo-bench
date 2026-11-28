"""Grading: run hidden tests against a finished build and map results to facts."""

from hippo.grade.grader import fact_scores, grade_workspace, parse_junit

__all__ = ["fact_scores", "grade_workspace", "parse_junit"]
