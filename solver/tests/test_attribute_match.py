from datetime import date

from constraints.dsl.models import ScheduleProblem
from solver.model import Assignment
from solver.solve import solve
from solver.verify import verify_solution


def attribute_problem(level: str) -> ScheduleProblem:
    return ScheduleProblem.model_validate(
        {
            "template": "custom",
            "horizon": {"start": "2026-12-07", "days": 1},
            "shifts": [
                {
                    "id": "day",
                    "start": "08:00",
                    "end": "16:00",
                    "demand": 1,
                    "requirements": {"store": "A"},
                }
            ],
            "employees": [
                {"id": "E1", "attributes": {"store": "A"}},
                {"id": "E2", "attributes": {"store": "B"}},
            ],
            "constraints": [
                {"type": "coverage", "level": "hard"},
                {"type": "attribute_match", "level": level, "weight": 5},
            ],
        }
    )


def test_hard_attribute_match_filters_mismatched_employee():
    result = solve(attribute_problem("hard"), time_limit_s=5)
    assert result.status in {"optimal", "feasible"}
    assert {a.employee_id for a in result.assignments} == {"E1"}
    assert result.violations == []


def test_soft_attribute_match_penalizes_mismatch():
    result = solve(attribute_problem("soft"), time_limit_s=5)
    assert result.status in {"optimal", "feasible"}
    assert {a.employee_id for a in result.assignments} == {"E1"}


def test_verify_reports_hard_attribute_violation():
    problem = attribute_problem("hard")
    violations = verify_solution(problem, [Assignment("E2", date(2026, 12, 7), "day")])
    assert any(item.constraint_type == "attribute_match" for item in violations)


def test_missing_attribute_is_mismatch_for_hard_constraint():
    problem = attribute_problem("hard")
    problem.employees[0].attributes = {}
    assert solve(problem, time_limit_s=5).status == "infeasible"
