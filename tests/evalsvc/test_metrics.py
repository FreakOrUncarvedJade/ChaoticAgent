from datetime import date

import pytest

from ssa.constraints.dsl.models import ScheduleProblem
from ssa.evalsvc.metrics import compute_metrics, constraint_prf, feasibility_detection_rate, gini
from ssa.evalsvc.worker import _summarize
from ssa.solver.model import Assignment


def problem() -> ScheduleProblem:
    return ScheduleProblem.model_validate(
        {
            "template": "call_center",
            "horizon": {"start": "2026-12-07", "days": 2},
            "shifts": [
                {"id": "day", "start": "08:00", "end": "16:00", "demand": 1},
                {"id": "night", "start": "00:00", "end": "08:00", "demand": 1},
            ],
            "employees": [{"id": "A", "skills": ["L1"]}, {"id": "B", "skills": ["L1"]}],
            "constraints": [{"type": "coverage", "level": "hard"}],
        }
    )


def test_gini_empty_and_all_zero_are_zero():
    assert gini([]) == 0.0
    assert gini([0.0, 0.0, 0.0]) == 0.0


def test_gini_equal_distribution_is_zero():
    assert gini([5.0, 5.0, 5.0]) == 0.0


def test_gini_concentrated_distribution():
    assert gini([0.0, 0.0, 0.0, 10.0]) == 0.75
    assert gini([1.0, 2.0, 3.0, 4.0]) == 0.25


def test_gini_rejects_negative_values():
    with pytest.raises(ValueError):
        gini([1.0, -1.0])


def test_constraint_prf_both_empty_is_perfect():
    assert constraint_prf(set(), set()) == {"precision": 1.0, "recall": 1.0, "f1": 1.0}


def test_constraint_prf_empty_prediction_scores_zero():
    assert constraint_prf(set(), {"coverage"}) == {"precision": 0.0, "recall": 0.0, "f1": 0.0}


def test_constraint_prf_partial_overlap():
    result = constraint_prf({"coverage", "rest_between_shifts"}, {"rest_between_shifts", "skill_match"})
    assert result == {"precision": 0.5, "recall": 0.5, "f1": 0.5}


def test_constraint_prf_extra_prediction_lowers_precision_only():
    result = constraint_prf({"coverage", "rest_between_shifts"}, {"coverage"})
    assert result == {"precision": 0.5, "recall": 1.0, "f1": 0.6667}


def test_compute_metrics_adds_gini_total_hours():
    assignments = [
        Assignment("A", date(2026, 12, 7), "day"),
        Assignment("A", date(2026, 12, 8), "day"),
    ]
    metrics = compute_metrics(problem(), assignments)
    # A 16h、B 0h：两人完全不均等
    assert metrics["gini_total_hours"] == 0.5
    assert metrics["gini_night_shifts"] == 0.0


def test_compute_metrics_adds_gini_night_shifts():
    assignments = [
        Assignment("A", date(2026, 12, 7), "night"),
        Assignment("B", date(2026, 12, 8), "day"),
    ]
    metrics = compute_metrics(problem(), assignments)
    assert metrics["gini_night_shifts"] == 0.5
    assert metrics["gini_total_hours"] == 0.0


def test_feasibility_detection_rate_matches_solver_status():
    rows = [
        {"method": "cp_sat", "feasible": True, "status": "optimal"},
        {"method": "cp_sat", "feasible": False, "status": "infeasible"},
        {"method": "cp_sat", "feasible": False, "status": "optimal"},
    ]
    assert feasibility_detection_rate(rows) == 0.6667
    assert feasibility_detection_rate([{"method": "greedy", "feasible": True, "status": "ok"}]) is None


def test_summary_keeps_unevaluable_metrics_null():
    row = {
        "scenario_id": "s1",
        "method": "cp_sat",
        "status": "optimal",
        "feasible": True,
        "hard_violations": 0,
        "cost": 100.0,
        "solve_time_s": 0.5,
    }
    summary = _summarize([row], [], provider="mock")
    assert summary["feasibility_detection_rate"] == 1.0
    assert summary["conflict_localization_accuracy"] is None
    assert summary["extraction_prf"] is None
    assert "mock 无法评估抽取" in summary["notes"]

    no_cp_sat = _summarize([{**row, "method": "greedy"}], [], provider="dashscope")
    assert no_cp_sat["feasibility_detection_rate"] is None
    assert any("cp_sat" in note for note in no_cp_sat["notes"])
