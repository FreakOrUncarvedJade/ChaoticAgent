import pytest

from constraints.dsl.models import ScheduleProblem
from solver.objective import ObjectiveWeights
from solver.solve import solve


def problem(employees, shifts, constraints, days=4):
    return ScheduleProblem.model_validate(
        {
            "template": "call_center",
            "horizon": {"start": "2026-12-07", "days": days},
            "shifts": shifts,
            "employees": employees,
            "constraints": constraints,
        }
    )


def test_preference_wanted_shift_guides_assignment():
    p = problem(
        employees=[
            {"id": "A", "skills": ["L1"], "hourly_cost": 20, "preferences": {"wanted_shifts": ["night"]}},
            {"id": "B", "skills": ["L1"], "hourly_cost": 20},
        ],
        shifts=[{"id": "night", "start": "00:00", "end": "08:00", "demand": 1}],
        constraints=[
            {"type": "coverage", "level": "hard"},
            {"type": "preference_satisfaction", "level": "soft", "weight": 1},
        ],
        days=2,
    )
    result = solve(p, time_limit_s=5)
    assert [a.employee_id for a in result.assignments] == ["A", "A"]


def test_preference_wanted_date_guides_assignment():
    from datetime import date

    p = problem(
        employees=[
            {
                "id": "A",
                "skills": ["L1"],
                "hourly_cost": 20,
                "max_weekly_hours": 8,
                "preferences": {"wanted_dates": ["2026-12-08"]},
            },
            {"id": "B", "skills": ["L1"], "hourly_cost": 20, "max_weekly_hours": 40},
        ],
        shifts=[{"id": "day", "start": "08:00", "end": "16:00", "demand": 1}],
        constraints=[
            {"type": "coverage", "level": "hard"},
            {"type": "preference_satisfaction", "level": "soft", "weight": 1},
        ],
        days=3,
    )
    result = solve(p, time_limit_s=5)
    assert [a.date for a in result.assignments if a.employee_id == "A"] == [date(2026, 12, 8)]


def test_preference_avoid_dates_guides_assignment():
    p = problem(
        employees=[
            {
                "id": "A",
                "skills": ["L1"],
                "hourly_cost": 20,
                "preferences": {"avoid_dates": ["2026-12-07"]},
            },
            {"id": "B", "skills": ["L1"], "hourly_cost": 20},
        ],
        shifts=[{"id": "day", "start": "08:00", "end": "16:00", "demand": 1}],
        constraints=[
            {"type": "coverage", "level": "hard"},
            {"type": "preference_satisfaction", "level": "soft", "weight": 1},
        ],
        days=1,
    )
    result = solve(p, time_limit_s=5)
    assert [a.employee_id for a in result.assignments] == ["B"]


def test_preference_avoid_date_shift_guides_assignment():
    p = problem(
        employees=[
            {
                "id": "A",
                "skills": ["L1"],
                "hourly_cost": 20,
                "preferences": {"avoid_date_shifts": [{"date": "2026-12-07", "shift_id": "night"}]},
            },
            {"id": "B", "skills": ["L1"], "hourly_cost": 20},
        ],
        shifts=[{"id": "night", "start": "22:00", "end": "06:00", "demand": 1}],
        constraints=[
            {"type": "coverage", "level": "hard"},
            {"type": "preference_satisfaction", "level": "soft", "weight": 1},
        ],
        days=1,
    )
    result = solve(p, time_limit_s=5)
    assert [a.employee_id for a in result.assignments] == ["B"]


def test_preference_wanted_targets_without_variables_are_ignored():
    """想要一个没资质/不存在的班次、或想要一个自己不可用的日期，都不能影响可行性。"""
    p = problem(
        employees=[
            {
                "id": "A",
                "skills": ["L1"],
                "hourly_cost": 20,
                "unavailable": ["2026-12-08"],
                "preferences": {"wanted_shifts": ["ghost"], "wanted_dates": ["2026-12-08"]},
            },
            {"id": "B", "skills": ["L1"], "hourly_cost": 20},
        ],
        shifts=[{"id": "day", "start": "08:00", "end": "16:00", "demand": 1}],
        constraints=[
            {"type": "coverage", "level": "hard"},
            {"type": "preference_satisfaction", "level": "soft", "weight": 1},
        ],
        days=2,
    )
    result = solve(p, time_limit_s=5)
    assert result.status in {"optimal", "feasible"}
    assert result.violations == []


def test_cost_prefers_cheaper_employee():
    p = problem(
        employees=[
            {"id": "CHEAP", "skills": ["L1"], "hourly_cost": 10},
            {"id": "PRICY", "skills": ["L1"], "hourly_cost": 40},
        ],
        shifts=[{"id": "day", "start": "08:00", "end": "16:00", "demand": 1}],
        constraints=[{"type": "coverage", "level": "hard"}],
        days=1,
    )
    result = solve(p, time_limit_s=5)
    assert [a.employee_id for a in result.assignments] == ["CHEAP"]
    assert result.metrics["cost"] == 80.0
    assert result.metrics["objective_scales"]["cost"] == 1.0


def test_fairness_balances_night_shifts():
    p = problem(
        employees=[
            {"id": "A", "skills": ["L1"], "hourly_cost": 20},
            {"id": "B", "skills": ["L1"], "hourly_cost": 20},
        ],
        shifts=[{"id": "night", "start": "00:00", "end": "08:00", "demand": 1}],
        constraints=[
            {"type": "coverage", "level": "hard"},
            {"type": "fairness", "level": "soft", "weight": 10, "params": {"metric": "night_shift_variance"}},
        ],
        days=4,
    )
    result = solve(p, time_limit_s=5)
    counts = {eid: sum(1 for a in result.assignments if a.employee_id == eid) for eid in ("A", "B")}
    assert counts == {"A": 2, "B": 2}
    assert result.metrics["night_variance"] == 0.0


def test_fairness_balances_weekend_shifts():
    p = ScheduleProblem.model_validate(
        {
            "template": "chain_store",
            "horizon": {"start": "2026-12-05", "days": 2},
            "shifts": [{"id": "day", "start": "08:00", "end": "16:00", "demand": 1}],
            "employees": [
                {"id": "A", "skills": ["L1"], "hourly_cost": 20},
                {"id": "B", "skills": ["L1"], "hourly_cost": 20},
            ],
            "constraints": [
                {"type": "coverage", "level": "hard"},
                {
                    "type": "fairness",
                    "level": "soft",
                    "weight": 10,
                    "params": {"metric": "weekend_shift_variance"},
                },
            ],
        }
    )
    result = solve(p, time_limit_s=5)
    counts = {eid: sum(1 for a in result.assignments if a.employee_id == eid) for eid in ("A", "B")}
    assert counts == {"A": 1, "B": 1}
    assert result.metrics["weekend_variance"] == 0.0


def test_soft_min_weekly_hours_balances_load():
    p = ScheduleProblem.model_validate(
        {
            "template": "call_center",
            "horizon": {"start": "2026-12-07", "days": 6},
            "shifts": [{"id": "day", "start": "08:00", "end": "16:00", "demand": 1}],
            "employees": [
                {"id": "A", "skills": ["L1"], "hourly_cost": 20},
                {"id": "B", "skills": ["L1"], "hourly_cost": 20},
            ],
            "constraints": [
                {"type": "coverage", "level": "hard"},
                {"type": "min_weekly_hours", "level": "soft", "weight": 1, "params": {"hours": 24}},
            ],
        }
    )
    result = solve(p, time_limit_s=5)
    counts = {eid: sum(1 for a in result.assignments if a.employee_id == eid) for eid in ("A", "B")}
    assert counts == {"A": 3, "B": 3}


def test_zero_fairness_weight_lets_cheapest_take_all():
    p = problem(
        employees=[
            {"id": "A", "skills": ["L1"], "hourly_cost": 20},
            {"id": "B", "skills": ["L1"], "hourly_cost": 21},
        ],
        shifts=[{"id": "night", "start": "00:00", "end": "08:00", "demand": 1}],
        constraints=[{"type": "coverage", "level": "hard"}],
        days=4,
    )
    from solver.objective import ObjectiveWeights

    result = solve(p, time_limit_s=5, weights=ObjectiveWeights(cost=1, fairness=0, preference=0))
    counts = {eid: sum(1 for a in result.assignments if a.employee_id == eid) for eid in ("A", "B")}
    assert counts == {"A": 4, "B": 0}


def test_weights_can_disable_fairness():
    p = problem(
        employees=[
            {"id": "A", "skills": ["L1"], "hourly_cost": 20},
            {"id": "B", "skills": ["L1"], "hourly_cost": 21},
        ],
        shifts=[{"id": "night", "start": "00:00", "end": "08:00", "demand": 1}],
        constraints=[
            {"type": "coverage", "level": "hard"},
            {"type": "fairness", "level": "soft", "weight": 10, "params": {"metric": "night_shift_variance"}},
        ],
        days=4,
    )

    default_result = solve(p, time_limit_s=5)
    counts = {eid: sum(1 for a in default_result.assignments if a.employee_id == eid) for eid in ("A", "B")}
    assert counts == {"A": 2, "B": 2}

    greedy = solve(p, time_limit_s=5, weights=ObjectiveWeights(cost=1, fairness=0, preference=0))
    counts = {eid: sum(1 for a in greedy.assignments if a.employee_id == eid) for eid in ("A", "B")}
    assert counts == {"A": 4, "B": 0}


def test_cancel_during_search_keeps_partial_solution():
    p = problem(
        employees=[
            {"id": "A", "skills": ["L1"], "hourly_cost": 20},
            {"id": "B", "skills": ["L1"], "hourly_cost": 20},
        ],
        shifts=[{"id": "day", "start": "08:00", "end": "16:00", "demand": 1}],
        constraints=[
            {"type": "coverage", "level": "hard"},
            {"type": "fairness", "level": "soft", "weight": 10, "params": {"metric": "night_shift_variance"}},
        ],
        days=4,
    )
    calls = {"count": 0}

    def cancel_check() -> bool:
        calls["count"] += 1
        return calls["count"] >= 2

    result = solve(p, time_limit_s=5, cancel_check=cancel_check)
    assert result.status == "cancelled"
    assert result.assignments


def test_tiny_positive_weight_raises():
    p = problem(
        employees=[
            {"id": "A", "skills": ["L1"], "hourly_cost": 20},
            {"id": "B", "skills": ["L1"], "hourly_cost": 20},
        ],
        shifts=[{"id": "night", "start": "00:00", "end": "08:00", "demand": 1}],
        constraints=[
            {"type": "coverage", "level": "hard"},
            {"type": "fairness", "level": "soft", "weight": 1, "params": {"metric": "night_shift_variance"}},
        ],
        days=2,
    )
    with pytest.raises(ValueError):
        solve(p, time_limit_s=5, weights=ObjectiveWeights(fairness=0.0001))


def test_cancel_check_short_circuits():
    p = problem(
        employees=[{"id": "A", "skills": ["L1"]}],
        shifts=[{"id": "day", "start": "08:00", "end": "16:00", "demand": 1}],
        constraints=[{"type": "coverage", "level": "hard"}],
        days=1,
    )
    result = solve(p, time_limit_s=5, cancel_check=lambda: True)
    assert result.status == "cancelled"
    assert result.optimal is False


def test_infeasible_returns_no_assignments_and_reason():
    p = problem(
        employees=[{"id": "A", "skills": ["L1"]}],
        shifts=[{"id": "day", "start": "08:00", "end": "16:00", "demand": 3}],
        constraints=[{"type": "coverage", "level": "hard"}],
        days=1,
    )
    result = solve(p, time_limit_s=5)
    assert result.status == "infeasible"
    assert result.assignments == []
    assert "不可行" in result.message
