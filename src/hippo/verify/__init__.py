"""The fidelity judge, its gate and the render-with-fidelity loop (SPEC §3.5)."""

from hippo.verify.gate import build_feedback, build_report, spot_check_sample
from hippo.verify.judge import JUDGE_PROMPT_HASH, BudgetExceeded, JudgeReplyError, judge_spec
from hippo.verify.loop import FidelityResult, render_with_fidelity
from hippo.verify.model import FactVerdict, FidelityReport
from hippo.verify.stage import VerifiedSpec, render_verified_to_store, verify_worst_case_usd

__all__ = [
    "JUDGE_PROMPT_HASH",
    "BudgetExceeded",
    "FactVerdict",
    "FidelityReport",
    "FidelityResult",
    "JudgeReplyError",
    "VerifiedSpec",
    "build_feedback",
    "build_report",
    "judge_spec",
    "render_verified_to_store",
    "render_with_fidelity",
    "spot_check_sample",
    "verify_worst_case_usd",
]
