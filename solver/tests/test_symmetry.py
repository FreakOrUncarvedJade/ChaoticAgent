from datetime import date

from constraints.dsl.models import ScheduleProblem
from solver.model import Assignment, build_model
from solver.solve import solve
from solver.symmetry import isomorphic_groups


def _problem(*, shifts, employees, constraints=None, days=1):
    return ScheduleProblem.model_validate(
        {
            "template": "call_center",
            "horizon": {"start": "2026-12-07", "days": days},
            "shifts": shifts,
            "employees": employees,
            "constraints": (
                constraints if constraints is not None else [{"type": "coverage", "level": "hard"}]
            ),
        }
    )


def _employees(count=3, **overrides):
    base = {"skills": ["L1"], "hourly_cost": 20, "max_weekly_hours": 40}
    base.update(overrides)
    return [{"id": f"E{i}", **base} for i in range(1, count + 1)]


DAY_SHIFT = [{"id": "day", "start": "08:00", "end": "16:00", "demand": 1}]


def test_isomorphic_groups_only_groups_identical_employees():
    problem = _problem(
        shifts=DAY_SHIFT,
        employees=[*_employees(3), {"id": "E4", "skills": ["L1"], "hourly_cost": 25, "max_weekly_hours": 40}],
    )
    ctx = build_model(problem)
    assert isomorphic_groups(ctx) == [["E1", "E2", "E3"]]


def test_isomorphic_groups_ignore_employees_without_variables():
    problem = _problem(
        shifts=[{"id": "day", "start": "08:00", "end": "16:00", "demand": 1, "required_skills": ["L2"]}],
        employees=_employees(2),
    )
    ctx = build_model(problem)
    assert isomorphic_groups(ctx) == []


def test_symmetry_breaking_assigns_lowest_ids_first():
    problem = _problem(shifts=DAY_SHIFT, employees=_employees(3))
    result = solve(problem, time_limit_s=5, symmetry_breaking=True)
    assert result.status == "optimal"
    assert result.assignments == [Assignment("E1", date(2026, 12, 7), "day")]


def test_symmetry_breaking_preserves_optimal_objective():
    shifts = [{"id": "day", "start": "08:00", "end": "16:00", "demand": 2}]
    constraints = [
        {"type": "coverage", "level": "hard"},
        {"type": "fairness", "level": "soft", "weight": 5, "params": {"metric": "night_shift_variance"}},
    ]
    problem = _problem(shifts=shifts, employees=_employees(4), constraints=constraints)
    plain = solve(problem, time_limit_s=5)
    broken = solve(problem, time_limit_s=5, symmetry_breaking=True)
    assert plain.status == broken.status == "optimal"
    assert plain.objective == broken.objective
    assert broken.violations == []


def test_symmetry_breaking_respects_reference_table():
    problem = _problem(shifts=DAY_SHIFT, employees=_employees(2))
    reference = [Assignment("E2", date(2026, 12, 7), "day")]
    result = solve(problem, time_limit_s=5, reference=reference, symmetry_breaking=True)
    assert result.status == "optimal"
    assert result.assignments == reference


def test_symmetry_breaking_respects_locked_assignments():
    problem = _problem(shifts=DAY_SHIFT, employees=_employees(2))
    locked = [Assignment("E2", date(2026, 12, 7), "day")]
    result = solve(problem, time_limit_s=5, locked=locked, symmetry_breaking=True)
    assert result.status == "optimal"
    assert result.assignments == locked


def test_symmetry_metrics_are_reported_only_when_enabled():
    problem = _problem(shifts=DAY_SHIFT, employees=_employees(3))
    plain = solve(problem, time_limit_s=5)
    assert "isomorphic_groups" not in plain.metrics
    broken = solve(problem, time_limit_s=5, symmetry_breaking=True)
    assert broken.metrics["isomorphic_groups"] == 1
    assert broken.metrics["isomorphic_employees"] == 3
    assert broken.metrics["symmetry_constraints"] == 2


def test_symmetry_breaking_handles_long_horizons():
    """70 个 0/1 位（10 天 × 7 班次）走前缀相等标志链，不再受二进制权重位数限制。"""
    shifts = [
        {"id": f"s{k}", "start": f"{(k * 4) % 24:02d}:00", "end": f"{(k * 4 + 4) % 24:02d}:00", "demand": 0}
        for k in range(7)
    ]
    shifts[0]["demand"] = 1
    problem = _problem(shifts=shifts, employees=_employees(2), days=10)
    result = solve(problem, time_limit_s=10, symmetry_breaking=True)
    assert result.status == "optimal"
    assert len(result.assignments) == 10
    # 字典序只固定首个差异位：horizon 第一天 00:00 的班次必须落到 E1
    assert Assignment("E1", date(2026, 12, 7), "s0") in result.assignments
    assert result.metrics["symmetry_constraints"] == 1
