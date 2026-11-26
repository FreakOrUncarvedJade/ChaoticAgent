from datetime import date

from constraints.dsl.models import ScheduleProblem
from solver.model import Assignment
from solver.verify import verify_solution


def base_problem():
    return ScheduleProblem.model_validate(
        {
            "template": "call_center",
            "horizon": {"start": "2026-12-07", "days": 2},
            "shifts": [
                {"id": "day", "start": "08:00", "end": "16:00", "demand": 1, "required_skills": ["L1"]}
            ],
            "employees": [{"id": "E1", "skills": ["L1"], "max_weekly_hours": 40}],
            "constraints": [
                {"type": "coverage", "level": "hard"},
                {"type": "max_weekly_hours", "level": "hard", "params": {"hours": 40}},
            ],
        }
    )


def test_prior_rest_shortage_is_reported():
    p = ScheduleProblem.model_validate(
        {
            "template": "call_center",
            "horizon": {"start": "2026-12-07", "days": 1},
            "shifts": [
                {"id": "morning", "start": "08:00", "end": "16:00", "demand": 1},
                {"id": "evening", "start": "16:00", "end": "00:00", "demand": 0},
            ],
            "employees": [{"id": "E1", "skills": ["L1"], "max_weekly_hours": 40}],
            "constraints": [
                {"type": "coverage", "level": "hard"},
                {"type": "rest_between_shifts", "level": "hard", "params": {"min_hours": 11}},
            ],
            "prior_assignments": [{"employee_id": "E1", "date": "2026-12-06", "shift_id": "evening"}],
        }
    )
    violations = verify_solution(p, [Assignment("E1", date(2026, 12, 7), "morning")])
    assert [v.constraint_type for v in violations] == ["rest_between_shifts"]
    assert "8.0h" in violations[0].message


def test_prior_consecutive_run_is_counted():
    p = ScheduleProblem.model_validate(
        {
            "template": "call_center",
            "horizon": {"start": "2026-12-07", "days": 1},
            "shifts": [{"id": "morning", "start": "08:00", "end": "16:00", "demand": 1}],
            "employees": [{"id": "E1", "skills": ["L1"], "max_weekly_hours": 40}],
            "constraints": [
                {"type": "coverage", "level": "hard"},
                {"type": "max_consecutive_days", "level": "hard", "params": {"max_days": 2}},
            ],
            "prior_assignments": [
                {"employee_id": "E1", "date": "2026-12-05", "shift_id": "morning"},
                {"employee_id": "E1", "date": "2026-12-06", "shift_id": "morning"},
            ],
        }
    )
    violations = verify_solution(p, [Assignment("E1", date(2026, 12, 7), "morning")])
    assert [v.constraint_type for v in violations] == ["max_consecutive_days"]
    assert violations[0].details["consecutive_days"] == 3


def test_valid_solution_has_no_violations():
    p = base_problem()
    assignments = [Assignment("E1", date(2026, 12, 7), "day"), Assignment("E1", date(2026, 12, 8), "day")]
    assert verify_solution(p, assignments) == []


def test_missing_coverage_is_reported():
    p = base_problem()
    violations = verify_solution(p, [])
    assert [v.constraint_type for v in violations] == ["coverage", "coverage"]
    assert "缺" in violations[0].message or "不足" in violations[0].message


def test_coverage_min_by_shift_is_verified():
    p = base_problem()
    p.constraints[0].params = {"min_by_shift": {"day": 2}}
    violations = verify_solution(p, [Assignment("E1", date(2026, 12, 7), "day")])
    coverage = [v for v in violations if v.constraint_type == "coverage"]
    assert coverage
    assert coverage[0].details["demand"] == 2


def test_skill_and_unavailable_violations_are_reported():
    p = base_problem()
    p.employees[0].skills = []
    p.employees[0].unavailable = [date(2026, 12, 8)]
    violations = verify_solution(p, [Assignment("E1", date(2026, 12, 8), "day")])
    codes = {v.constraint_type for v in violations}
    assert {"skill_match", "unavailable"} <= codes


def test_rest_violation_is_reported():
    p = ScheduleProblem.model_validate(
        {
            "template": "call_center",
            "horizon": {"start": "2026-12-07", "days": 2},
            "shifts": [
                {
                    "id": "evening",
                    "start": "16:00",
                    "end": "00:00",
                    "demand": 0,
                    "demand_by_weekday": {"0": 1},
                },
                {
                    "id": "morning",
                    "start": "08:00",
                    "end": "16:00",
                    "demand": 0,
                    "demand_by_weekday": {"1": 1},
                },
            ],
            "employees": [{"id": "E1", "skills": ["L1"], "max_weekly_hours": 40}],
            "constraints": [
                {"type": "coverage", "level": "hard"},
                {"type": "rest_between_shifts", "level": "hard", "params": {"min_hours": 11}},
            ],
        }
    )
    assignments = [
        Assignment("E1", date(2026, 12, 7), "evening"),
        Assignment("E1", date(2026, 12, 8), "morning"),
    ]
    codes = {v.constraint_type for v in verify_solution(p, assignments)}
    assert codes == {"rest_between_shifts"}


def test_weekly_hours_violation_is_reported():
    p = base_problem()
    p.employees[0].max_weekly_hours = 8
    assignments = [
        Assignment("E1", date(2026, 12, 7), "day"),
        Assignment("E1", date(2026, 12, 8), "day"),
    ]
    codes = {v.constraint_type for v in verify_solution(p, assignments)}
    assert "max_weekly_hours" in codes


def test_consecutive_days_violation_is_reported():
    p = ScheduleProblem.model_validate(
        {
            "template": "call_center",
            "horizon": {"start": "2026-12-07", "days": 4},
            "shifts": [{"id": "day", "start": "08:00", "end": "16:00", "demand": 1}],
            "employees": [{"id": "E1", "skills": ["L1"], "max_weekly_hours": 40}],
            "constraints": [
                {"type": "coverage", "level": "hard"},
                {"type": "max_consecutive_days", "level": "hard", "params": {"max_days": 2}},
            ],
        }
    )
    assignments = [Assignment("E1", date(2026, 12, 7 + i), "day") for i in range(4)]
    codes = {v.constraint_type for v in verify_solution(p, assignments)}
    assert "max_consecutive_days" in codes


def test_out_of_horizon_assignment_is_reported():
    p = base_problem()
    violations = verify_solution(p, [Assignment("E1", date(2026, 12, 9), "day")])
    assert any(v.constraint_type == "reference" for v in violations)
    assert all(v.constraint_index == -1 for v in violations if v.constraint_type == "reference")


def test_forbidden_succession_is_reported():
    p = ScheduleProblem.model_validate(
        {
            "template": "call_center",
            "horizon": {"start": "2026-12-07", "days": 2},
            "shifts": [
                {"id": "morning", "start": "08:00", "end": "16:00", "demand": 0},
                {"id": "evening", "start": "16:00", "end": "00:00", "demand": 0},
            ],
            "employees": [{"id": "E1", "skills": ["L1"], "max_weekly_hours": 60}],
            "constraints": [
                {"type": "coverage", "level": "hard"},
                {
                    "type": "forbidden_successions",
                    "level": "hard",
                    "params": {"pairs": [["morning", "evening"]]},
                },
            ],
        }
    )
    violations = verify_solution(
        p,
        [
            Assignment("E1", date(2026, 12, 7), "morning"),
            Assignment("E1", date(2026, 12, 8), "evening"),
        ],
    )
    assert [v.constraint_type for v in violations] == ["forbidden_successions"]
