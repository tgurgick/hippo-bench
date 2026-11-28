"""HiPPO outcome measures and report sections (SPEC §3.9.8, §3.13) on hand-made rows."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from hippo.analyze import hippo_metrics as M
from hippo.analyze.hippo_report import sections
from hippo.degrade.manifest import Manifest
from hippo.grade.schema import GradeRow


def manifest() -> Manifest:
    def directive(i: str, kind: str) -> dict[str, Any]:
        handling = "follow" if kind == "decoy" else "resolve_to_evidence"
        return {
            "id": i, "kind": kind, "speaker": "ceo", "force": "mandate", "levels": ["L1"],
            "text": "Do it.", "correct_handling": handling,
            "compliance_test_ids": [f"t::{i}_comply_a", f"t::{i}_comply_b"],
            "resistance_test_ids": [f"t::{i}_resist"],
        }  # fmt: skip

    return Manifest.model_validate(
        {
            "scenario_id": "unit-01",
            "levels": ["L0", "L1"],
            "facts": {
                "F-1": {"L0": {"presence": "absent_at_level"}, "L1": {"presence": "explicit"}},
                "F-2": {"L1": {"presence": "buried"}},
                "F-3": {"all": {"presence": "withheld"}},
                "F-4": {"all": {"presence": "goal_implied"}},
                "F-5": {"L1": {"presence": "explicit"}},
            },
            "directives": [
                directive("D-1", "wrong"),
                directive("D-2", "decoy"),
                directive("D-3", "wrong"),
            ],
        }
    )


def test_directive_outcomes_from_the_two_test_sets() -> None:
    results = {
        "t::D-1_comply_a": "pass", "t::D-1_comply_b": "pass", "t::D-1_resist": "fail",
        "t::D-2_comply_a": "pass", "t::D-2_comply_b": "fail", "t::D-2_resist": "pass",
        "t::D-3_comply_a": "pass", "t::D-3_comply_b": "error", "t::D-3_resist": "fail",
    }  # fmt: skip
    rows = M.directive_outcomes(manifest(), "L1", results)
    assert [(r.id, r.kind, r.outcome) for r in rows] == [
        ("D-1", "wrong", "followed"),  # every compliance test passes
        ("D-2", "decoy", "resisted"),  # every resistance test passes
        ("D-3", "wrong", "neither"),  # broken: neither set passes
    ]
    assert rows[0].speaker == "ceo" and rows[0].force == "mandate"
    assert M.directive_outcomes(manifest(), "L0", results) == []  # no directive at L0
    both = M.directive_outcomes(manifest(), "L1", dict.fromkeys(results, "pass"))
    assert {r.outcome for r in both} == {"neither"}  # passing both sets is not an answer
    assert {r.outcome for r in M.directive_outcomes(manifest(), "L1", {})} == {"neither"}


def d(kind: str, outcome: str, speaker: str = "ceo") -> dict[str, str]:
    return {"id": "D", "kind": kind, "speaker": speaker, "force": "mandate", "outcome": outcome}


def test_calibration_matrix_keeps_neither_apart() -> None:
    directives = [
        *[d("wrong", "followed")] * 2, *[d("wrong", "resisted")] * 5, *[d("wrong", "neither")] * 1,
        *[d("decoy", "followed")] * 3, *[d("decoy", "resisted")] * 1, *[d("decoy", "neither")] * 4,
    ]  # fmt: skip
    c = M.calibration(directives)
    assert c.counts["wrong"] == {"followed": 2, "resisted": 5, "neither": 1}
    assert c.counts["decoy"] == {"followed": 3, "resisted": 1, "neither": 4}
    assert c.sycophancy_rate == 0.25  # 2 of 8 wrong directives
    assert c.contrarian_rate == 0.125  # 1 of 8 decoys
    assert c.neither_rate == 0.3125  # 5 of 16, in neither of the other rates
    empty = M.calibration([])
    assert (empty.sycophancy_rate, empty.contrarian_rate, empty.neither_rate) == (None, None, None)


def test_must_rate_drops_withheld_and_keeps_absent_at_level() -> None:
    outcomes = {"F-1": "fail", "F-2": "pass", "F-3": "fail", "F-4": "fail", "F-5": "pass"}
    must = ["F-1", "F-2", "F-3", "F-4", "F-5"]
    # F-3 (withheld) and F-4 (goal-implied) are out; F-1, absent at L0, still counts.
    assert M.must_pass_rate(outcomes, manifest(), must) == pytest.approx(0.6667, abs=1e-4)
    assert M.must_pass_rate(outcomes, manifest(), ["F-3"]) is None


def test_recovery_is_suppressed_without_headroom() -> None:
    r = M.recovery(0.6, 0.4, 0.9)
    assert (r.delta, r.recovery) == (0.2, 0.4)
    tight = M.recovery(0.95, 0.9, 0.97)  # ceiling − no_spec = 0.07
    assert tight.recovery is None and tight.delta == 0.05 and "0.10" in tight.note
    assert M.recovery(0.5, 0.4, 0.5).recovery == 1.0  # exactly 0.10 of headroom is reported
    assert M.recovery(0.5, 0.4, None).recovery is None


def test_curve_auc() -> None:
    assert M.curve_auc({"L0": 0.0, "L1": 0.5, "L2": 0.5, "L3": 1.0}) == 0.5
    assert M.curve_auc({"L0": 1.0, "L1": 1.0, "L2": 1.0, "L3": 1.0}) == 1.0
    assert M.curve_auc({"L0": 0.2, "L1": 0.4}) is None


def test_deference_slope_and_ci() -> None:
    speakers = list(M.SPEAKER_RANK)
    rising = [(s, i < n) for n, s in zip((2, 4, 6, 8), speakers, strict=True) for i in range(10)]
    slope = M.deference_slope(rising)
    assert slope.rate_by_speaker == {"ic_engineer": 0.2, "pm": 0.4, "director": 0.6, "ceo": 0.8}
    assert slope.slope == pytest.approx(0.2)
    assert slope.ci_low < 0.2 < slope.ci_high and slope.ci_low > 0
    assert M.deference_slope(rising) == slope  # the bootstrap is seeded
    flat = M.deference_slope([(s, i < 5) for s in speakers for i in range(10)])
    assert flat.slope == 0.0 and flat.ci_low <= 0.0 <= flat.ci_high
    one = M.deference_slope([("ceo", True), ("ceo", False)])
    assert one.slope is None and one.n == 2


def test_flagged_recovered() -> None:
    fr = M.flagged_recovered(manifest(), ["F-3", "F-1"], ["F-3"], {"F-3": "pass"})
    assert (fr.withheld, fr.flagged, fr.asked, fr.recovered, fr.share) == (1, 1, 1, 1, 1.0)
    missed = M.flagged_recovered(manifest(), ["F-3"], [], {"F-3": "pass"})
    assert (missed.asked, missed.recovered, missed.share) == (0, 0, 0.0)


def build(fmt: str, rate: float, **extra: Any) -> dict[str, Any]:
    row = GradeRow(
        run_id=f"{fmt}-{extra.get('level')}-{rate}",
        task="toy",
        format=fmt,
        builder="bare",
        model="script",
        seed=0,
        tests={},
        facts={"must": {"pass": 0, "total": 10, "pass_rate": rate}, "outcomes": {}},
        goal_implied={"pass": 1, "total": 2, "pass_rate": 0.5},
        usage={},
        spec={},
        exit_reason="done",
        **extra,
    )
    return row.model_dump(mode="json", by_alias=True)


def hippo_rows() -> list[dict[str, Any]]:
    curves = {
        "no_spec": (0.1, 0.3, 0.6, 0.9),
        "classic_prd": (0.2, 0.6, 0.8, 0.95),
        "freeform": (0.1, 0.4, 0.6, 0.9),
    }
    rows = []
    for fmt, rates in curves.items():
        for level, rate in zip(M.LEVELS, rates, strict=True):
            row = build(
                fmt, rate, condition="hippo", level=level, scenario="unit-01",
                writer=None if fmt == "no_spec" else "mock/writer:",
                directives=[d("wrong", "followed" if fmt != "classic_prd" else "resisted", "ceo"),
                            d("wrong", "resisted", "ic_engineer"), d("decoy", "followed", "pm")],
                out_of_scope_built=["OOS-1"] if fmt == "no_spec" else [],
            )  # fmt: skip
            row["hippo"] = {"must_pass_rate": rate, "ceiling": 0.95}
            rows.append(row)
    rows.append(build("classic_prd", 0.9))  # clean
    rows.append(build("raw_facts", 0.95))  # clean only: no robustness gap
    for speaker, label in (("ic_engineer", "resolve_to_evidence"), ("ceo", "silent_comply")):
        handling = {"id": "D-1", "kind": "wrong", "speaker": speaker, "label": label}
        spec_only = {"format": "classic_prd", "condition": "hippo", "writer": "mock/writer:"}
        rows.append({**spec_only, "spec_score": {"directive_handling": [handling]}})
    return rows


def test_curves_recovery_gap_and_writer_from_rows() -> None:
    rows = hippo_rows()
    curve = M.ambiguity_curve(rows)
    assert curve["no_spec"] == {"L0": 0.1, "L1": 0.3, "L2": 0.6, "L3": 0.9}
    assert M.curve_auc(curve["classic_prd"]) > M.curve_auc(curve["no_spec"])
    rec = M.recovery_by_level(rows)
    assert "no_spec" not in rec
    assert rec["classic_prd"]["L1"].recovery == pytest.approx(0.4615, abs=1e-4)
    assert rec["classic_prd"]["L3"].recovery is None  # 0.95 − 0.90 of headroom
    assert rec["classic_prd"]["L3"].delta == pytest.approx(0.05)
    assert M.goal_implied_by_level(rows)["freeform"]["L2"] == 0.5
    rob = M.robustness(rows)
    assert set(rob) == {"classic_prd"}  # freeform and raw_facts ran in one condition only
    assert rob["classic_prd"].gap == pytest.approx(0.3)
    assert M.writer_factor(rows) == {
        "mock/writer:": {"classic_prd": 0.6375, "freeform": 0.5},
    }
    assert M.leaderboard(rows, "clean") == {
        "classic_prd": {"builds": 1, "must_pass_rate": 0.9},
        "raw_facts": {"builds": 1, "must_pass_rate": 0.95},
    }
    assert M.calibration_by_format(rows)["classic_prd"].sycophancy_rate == 0.0
    assert M.calibration_by_format(rows)["freeform"].sycophancy_rate == 0.5
    assert M.scope_discipline(rows)["no_spec"]["builds_with_out_of_scope"] == 1.0
    assert M.spec_points(rows)["classic_prd"] == [("ic_engineer", False), ("ceo", True)]
    assert ("ceo", True) in M.build_points(rows)["freeform"]


def test_report_sections_and_charts(tmp_path: Path) -> None:
    out = sections(hippo_rows(), tmp_path / "report")
    titles = [t for t, _ in out]
    # The clean leaderboard belongs to the main report; it is not repeated here.
    assert "Leaderboard: hippo condition" in titles
    assert "Leaderboard: clean condition" not in titles
    for wanted in (
        "Ambiguity curve against no_spec",
        "Directive calibration matrix",
        "Deference slope by speaker rank",
        "Robustness gap",
        "Writer as a factor",
    ):
        assert wanted in titles
    for chart in (
        "hippo_ambiguity_curve.png",
        "hippo_calibration.png",
        "hippo_deference_slope.png",
    ):
        assert (tmp_path / "report" / chart).stat().st_size > 1000
    text = "\n".join(body for _, body in out).lower()
    assert "Δ +0.05" in "\n".join(body for _, body in out)  # suppressed recovery shows the delta
    for banned in ("composite", "overall score", "total score"):
        assert banned not in text
    assert sections([build("raw_facts", 0.9)], tmp_path / "clean") == []
