from datetime import date

from constraints.dsl.models import ScheduleProblem
from constraints.dsl.templates import load_template
from solver.explain import _binding, explain
from solver.model import Assignment
from solver.solve import solve


def test_explanation_lists_binding_coverage_and_costs():
    problem = load_template("call_center")
    result = solve(problem, time_limit_s=10)
    exp = explain(problem, result)
    assert "排班" in exp.summary
    assert exp.cost["total"] == result.metrics["cost"]
    assert exp.fairness["night_variance"] == result.metrics["night_variance"]
    # 所有时段正好满足需求时 coverage 是紧的
    assert any("覆盖" in b for b in exp.binding)
    assert set(exp.per_employee) == {e.id for e in problem.employees}


def test_binding_uses_min_by_shift_as_effective_demand():
    p = ScheduleProblem.model_validate(
        {
            "template": "call_center",
            "horizon": {"start": "2026-12-07", "days": 2},
            "shifts": [{"id": "day", "start": "08:00", "end": "16:00", "demand": 1}],
            "employees": [
                {"id": "E1", "skills": ["L1"], "max_weekly_hours": 40},
                {"id": "E2", "skills": ["L1"], "max_weekly_hours": 40},
            ],
            "constraints": [{"type": "coverage", "level": "hard", "params": {"min_by_shift": {"day": 2}}}],
        }
    )
    assignments = [
        Assignment("E1", date(2026, 12, 7), "day"),
        Assignment("E2", date(2026, 12, 7), "day"),
        Assignment("E1", date(2026, 12, 8), "day"),
        Assignment("E2", date(2026, 12, 8), "day"),
    ]
    assert any("覆盖" in line for line in _binding(p, assignments))


def test_infeasible_result_explains_failure_without_crashing():
    problem = load_template("call_center")
    for s in problem.shifts:
        s.demand = 999
    result = solve(problem, time_limit_s=3)
    exp = explain(problem, result)
    assert "不可行" in exp.summary
    assert exp.per_employee == {}
    assert exp.violations == []


def test_binding_uses_each_employees_own_weekly_cap():
    problem = load_template("call_center")
    unavailable = {d for e in problem.employees if e.id == "E03" for d in e.unavailable}
    dates = [d for d in problem.dates() if d not in unavailable]
    assignments = [Assignment("E09", d, "morning") for d in dates[:3]]
    assignments += [Assignment("E04", d, "morning") for d in dates[:4]]

    lines = _binding(problem, assignments)
    cap_line = next(line for line in lines if line.startswith("以下员工已达到周工时上限"))
    assert "E09" in cap_line
    assert "E04" not in cap_line
