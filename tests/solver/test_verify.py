from datetime import date

from ssa.constraints.dsl.models import ScheduleProblem
from ssa.solver.model import Assignment
from ssa.solver.verify import verify_solution


def base_problem():
    return ScheduleProblem.model_validate(
        {
            "template": "call_center",
            "horizon": {"start": "2026-12-07", "days": 2},
            "shifts": [{"id": "day", "start": "08:00", "end": "16:00", "demand": 1, "required_skills": ["L1"]}],
            "employees": [{"id": "E1", "skills": ["L1"], "max_weekly_hours": 40}],
            "constraints": [
                {"type": "coverage", "level": "hard"},
                {"type": "max_weekly_hours", "level": "hard", "params": {"hours": 40}},
            ],
        }
    )


def test_valid_solution_has_no_violations():
    p = base_problem()
    assignments = [Assignment("E1", date(2026, 12, 7), "day"), Assignment("E1", date(2026, 12, 8), "day")]
    assert verify_solution(p, assignments) == []


def test_missing_coverage_is_reported():
    p = base_problem()
    violations = verify_solution(p, [])
    assert [v.constraint_type for v in violations] == ["coverage", "coverage"]
    assert "缺" in violations[0].message or "不足" in violations[0].message


def test_skill_and_unavailable_violations_are_reported():
    p = base_problem()
    p.employees[0].skills = []
    p.employees[0].unavailable = [date(2026, 12, 8)]
    violations = verify_solution(p, [Assignment("E1", date(2026, 12, 8), "day")])
    codes = {v.constraint_type for v in violations}
    assert {"skill_match", "unavailable"} <= codes
