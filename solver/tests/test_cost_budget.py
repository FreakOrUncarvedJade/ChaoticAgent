from datetime import date

import pytest
from pydantic import ValidationError

from constraints.dsl.models import ScheduleProblem
from solver.model import Assignment
from solver.solve import solve
from solver.verify import verify_solution


def _problem(max_cost: float | None, *, days: int = 2, hourly_cost: float = 20) -> ScheduleProblem:
    constraints: list[dict] = [{"type": "coverage", "level": "hard"}]
    if max_cost is not None:
        constraints.append(
            {"type": "cost_budget", "level": "hard", "params": {"max_cost": max_cost}}
        )
    return ScheduleProblem.model_validate(
        {
            "template": "call_center",
            "horizon": {"start": "2026-12-07", "days": days},
            "shifts": [{"id": "day", "start": "08:00", "end": "16:00", "demand": 1}],
            "employees": [
                {"id": "E1", "skills": [], "hourly_cost": hourly_cost, "max_weekly_hours": 40}
            ],
            "constraints": constraints,
        }
    )


def test_budget_within_limit_is_feasible():
    """2 天 × 8 小时 × 20 元 = 320 元，预算 400 元时应可排且不超预算。"""
    result = solve(_problem(400), time_limit_s=5)
    assert result.status in {"optimal", "feasible"}
    assert result.metrics["cost"] <= 400
    assert result.violations == []


def test_budget_below_required_cost_is_infeasible():
    """覆盖需求本身就要 320 元，预算 100 元时必须显式不可行而不是悄悄超支。"""
    result = solve(_problem(100), time_limit_s=5)
    assert result.status == "infeasible"
    assert result.assignments == []


def test_negative_budget_is_rejected_at_parse_time():
    with pytest.raises(ValidationError):
        _problem(-1)


def test_verify_flags_assignment_over_budget():
    problem = _problem(100)
    assignments = [
        Assignment(employee_id="E1", date=date(2026, 12, 7), shift_id="day"),
        Assignment(employee_id="E1", date=date(2026, 12, 8), shift_id="day"),
    ]
    violations = verify_solution(problem, assignments)
    budget_violations = [v for v in violations if v.constraint_type == "cost_budget"]
    assert budget_violations
    assert budget_violations[0].constraint_index == 1
    assert budget_violations[0].details["limit"] == 100
    assert budget_violations[0].details["cost"] == 320