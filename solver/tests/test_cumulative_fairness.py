from datetime import date

from constraints.dsl.models import ScheduleProblem
from solver.solve import solve


def _problem(history: dict[str, int] | None) -> ScheduleProblem:
    params = {"metric": "night_shift_variance"}
    if history is not None:
        params["history"] = history
    return ScheduleProblem.model_validate(
        {
            "template": "call_center",
            "horizon": {"start": "2026-12-07", "days": 1},
            "shifts": [{"id": "night", "start": "00:00", "end": "08:00", "demand": 1}],
            "employees": [
                {"id": "E1", "skills": [], "hourly_cost": 20, "max_weekly_hours": 40},
                {"id": "E2", "skills": [], "hourly_cost": 20, "max_weekly_hours": 40},
            ],
            "constraints": [
                {"type": "coverage", "level": "hard"},
                {"type": "fairness", "level": "soft", "weight": 5, "params": params},
            ],
        }
    )


def test_history_sends_night_to_the_underloaded_employee():
    """E1 上周期已上 3 个夜班、E2 为 0：本周期夜班应给 E2。"""
    result = solve(_problem({"E1": 3}), time_limit_s=5)
    assert result.status in {"optimal", "feasible"}
    assert [(a.employee_id, a.date) for a in result.assignments] == [("E2", date(2026, 12, 7))]


def test_without_history_both_employees_are_interchangeable():
    result = solve(_problem(None), time_limit_s=5)
    assert result.status in {"optimal", "feasible"}
    assert len(result.assignments) == 1
    assert result.violations == []
