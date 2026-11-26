from collections import Counter
from datetime import date

from constraints.dsl.models import ScheduleProblem
from solver.constraints import add_hard_constraints, interval_requirements
from solver.explain import explain
from solver.model import Assignment, build_model
from solver.solve import solve
from solver.verify import verify_solution


def _problem(*, shifts, employees, intervals, days=1, start="2026-12-07", constraints=None):
    return ScheduleProblem.model_validate(
        {
            "template": "call_center",
            "horizon": {"start": start, "days": days},
            "shifts": shifts,
            "employees": employees,
            "constraints": (
                constraints
                if constraints is not None
                else [{"type": "coverage", "level": "hard", "params": {"source": "interval_demand"}}]
            ),
            "demand_intervals": intervals,
        }
    )


def _employees(count=3):
    return [
        {"id": f"E{i}", "skills": ["L1"], "hourly_cost": 20, "max_weekly_hours": 40}
        for i in range(1, count + 1)
    ]


def test_interval_demand_sets_each_days_headcount():
    p = _problem(
        shifts=[{"id": "day", "start": "08:00", "end": "16:00", "demand": 0}],
        employees=_employees(),
        intervals=[
            {"weekday": 0, "start": "08:00", "end": "10:00", "agents_required": 2},
            {"weekday": 1, "start": "08:00", "end": "10:00", "agents_required": 2},
        ],
        days=2,
    )
    result = solve(p, time_limit_s=5)
    assert result.status in {"optimal", "feasible"}
    per_day = Counter(a.date for a in result.assignments)
    assert per_day[date(2026, 12, 7)] == 2
    assert per_day[date(2026, 12, 8)] == 2
    assert result.violations == []


def test_solver_ignores_arrivals_provenance():
    """求解器只认 agents_required；arrivals 仅溯源，不应影响排班结果。"""
    shift = [{"id": "day", "start": "08:00", "end": "16:00", "demand": 0}]
    low = _problem(
        shifts=shift,
        employees=_employees(),
        intervals=[{"weekday": 0, "start": "08:00", "end": "10:00", "agents_required": 1, "arrivals": 1}],
    )
    high = _problem(
        shifts=shift,
        employees=_employees(),
        intervals=[{"weekday": 0, "start": "08:00", "end": "10:00", "agents_required": 1, "arrivals": 999}],
    )
    low_result = solve(low, time_limit_s=5)
    high_result = solve(high, time_limit_s=5)
    assert len(low_result.assignments) == len(high_result.assignments) == 1
    assert high_result.violations == []


def test_second_interval_covered_by_same_shifts_does_not_add_headcount():
    p = _problem(
        shifts=[{"id": "day", "start": "08:00", "end": "16:00", "demand": 0}],
        employees=_employees(),
        intervals=[
            {"weekday": 0, "start": "08:00", "end": "10:00", "agents_required": 2},
            {"weekday": 0, "start": "10:00", "end": "11:00", "agents_required": 1},
        ],
        days=1,
    )
    result = solve(p, time_limit_s=5)
    assert result.status in {"optimal", "feasible"}
    assert Counter(a.date for a in result.assignments)[date(2026, 12, 7)] == 2


def test_overnight_shift_on_previous_day_covers_next_day_interval():
    p = _problem(
        shifts=[{"id": "night", "start": "22:00", "end": "06:00", "demand": 0}],
        employees=[{"id": "E1", "skills": ["L1"], "hourly_cost": 20, "max_weekly_hours": 40}],
        intervals=[{"date": "2026-12-08", "start": "00:00", "end": "02:00", "agents_required": 1}],
        days=2,
    )
    result = solve(p, time_limit_s=5)
    assert result.status in {"optimal", "feasible"}
    assert result.assignments == [Assignment("E1", date(2026, 12, 7), "night")]
    assert result.violations == []


def test_skill_specific_interval_only_counts_qualified_shifts():
    """技能需求只能由要求该技能的班次满足；无资质员工当日仍可排其他班次。"""
    p = _problem(
        shifts=[
            {
                "id": "early-nurse",
                "start": "07:00",
                "end": "15:00",
                "demand": 0,
                "required_skills": ["nurse"],
            },
        ],
        employees=[
            {"id": "N1", "skills": ["nurse"], "hourly_cost": 20, "max_weekly_hours": 40},
            {"id": "D1", "skills": ["doctor"], "hourly_cost": 20, "max_weekly_hours": 40},
        ],
        intervals=[{"weekday": 0, "start": "07:00", "end": "15:00", "agents_required": 1, "skill": "nurse"}],
    )
    result = solve(p, time_limit_s=5)
    assert result.status in {"optimal", "feasible"}
    assert result.assignments == [Assignment("N1", date(2026, 12, 7), "early-nurse")]
    assert result.violations == []


def test_default_source_still_enforces_shift_demand():
    p = _problem(
        shifts=[{"id": "day", "start": "08:00", "end": "16:00", "demand": 1}],
        employees=_employees(),
        intervals=[],
        days=1,
        constraints=[{"type": "coverage", "level": "hard"}],
    )
    result = solve(p, time_limit_s=5)
    assert result.status in {"optimal", "feasible"}
    assert Counter(a.date for a in result.assignments)[date(2026, 12, 7)] == 1
    assert result.violations == []


def test_verify_reports_interval_shortage_with_details():
    p = _problem(
        shifts=[{"id": "day", "start": "08:00", "end": "16:00", "demand": 0}],
        employees=_employees(2),
        intervals=[{"weekday": 0, "start": "08:00", "end": "10:00", "agents_required": 2}],
        days=1,
    )
    violations = verify_solution(p, [Assignment("E1", date(2026, 12, 7), "day")])
    assert len(violations) == 1
    violation = violations[0]
    assert violation.constraint_type == "coverage"
    assert violation.constraint_index == 0
    assert "2026-12-07 08:00-10:00 覆盖不足：缺 1 人" == violation.message
    assert violation.details == {
        "date": "2026-12-07",
        "interval_start": "08:00",
        "interval_end": "10:00",
        "agents_required": 2,
        "assigned": 1,
    }


def test_verify_accepts_fully_covered_intervals():
    p = _problem(
        shifts=[{"id": "day", "start": "08:00", "end": "16:00", "demand": 0}],
        employees=_employees(2),
        intervals=[{"weekday": 0, "start": "08:00", "end": "10:00", "agents_required": 2}],
        days=1,
    )
    assignments = [
        Assignment("E1", date(2026, 12, 7), "day"),
        Assignment("E2", date(2026, 12, 7), "day"),
    ]
    assert verify_solution(p, assignments) == []


def test_explain_reports_tight_interval_coverage():
    p = _problem(
        shifts=[{"id": "day", "start": "08:00", "end": "16:00", "demand": 0}],
        employees=_employees(2),
        intervals=[{"weekday": 0, "start": "08:00", "end": "10:00", "agents_required": 2}],
        days=1,
    )
    result = solve(p, time_limit_s=5)
    assert result.status in {"optimal", "feasible"}
    exp = explain(p, result)
    assert any("时间片覆盖处于紧状态" in line for line in exp.binding)


def test_interval_requirements_merge_intervals_covered_by_same_shifts():
    p = _problem(
        shifts=[
            {"id": "day", "start": "08:00", "end": "16:00", "demand": 0},
            {"id": "half", "start": "08:00", "end": "12:00", "demand": 0},
        ],
        employees=_employees(3),
        intervals=[
            {"weekday": 0, "start": "08:00", "end": "08:30", "agents_required": 2},
            {"weekday": 0, "start": "08:30", "end": "09:00", "agents_required": 3},
            {"weekday": 0, "start": "12:00", "end": "12:30", "agents_required": 1},
        ],
    )
    merged = interval_requirements(p, date(2026, 12, 7))
    day = frozenset({(date(2026, 12, 7), "day")})
    both = frozenset({(date(2026, 12, 7), "day"), (date(2026, 12, 7), "half")})
    assert merged == {both: 3, day: 1}


def test_merged_interval_group_uses_peak_requirement():
    p = _problem(
        shifts=[{"id": "day", "start": "08:00", "end": "16:00", "demand": 0}],
        employees=_employees(5),
        intervals=[
            {"weekday": 0, "start": "08:00", "end": "08:30", "agents_required": 1},
            {"weekday": 0, "start": "08:30", "end": "09:00", "agents_required": 4},
            {"weekday": 0, "start": "09:00", "end": "09:30", "agents_required": 2},
        ],
    )
    result = solve(p, time_limit_s=5)
    assert result.status in {"optimal", "feasible"}
    assert Counter(a.date for a in result.assignments)[date(2026, 12, 7)] == 4
    assert result.violations == []


def test_interval_max_agents_caps_headcount():
    """无其他目标牵引时求解器会尽量多排；日级上限必须把它压回 max_agents。"""
    from ortools.sat.python import cp_model

    p = _problem(
        shifts=[{"id": "day", "start": "08:00", "end": "16:00", "demand": 0}],
        employees=_employees(4),
        intervals=[{"weekday": 0, "start": "08:00", "end": "10:00", "agents_required": 1, "max_agents": 2}],
        days=1,
    )
    ctx = build_model(p)
    add_hard_constraints(ctx)
    ctx.model.Maximize(sum(ctx.x.values()))
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    assert solver.Solve(ctx.model) == cp_model.OPTIMAL
    assert sum(solver.Value(var) for var in ctx.x.values()) == 2


def test_interval_max_agents_merges_tightest_cap_for_same_shifts():
    from ortools.sat.python import cp_model

    p = _problem(
        shifts=[{"id": "day", "start": "08:00", "end": "16:00", "demand": 0}],
        employees=_employees(4),
        intervals=[
            {"weekday": 0, "start": "08:00", "end": "09:00", "agents_required": 1, "max_agents": 3},
            {"weekday": 0, "start": "09:00", "end": "10:00", "agents_required": 1, "max_agents": 1},
        ],
        days=1,
    )
    ctx = build_model(p)
    add_hard_constraints(ctx)
    ctx.model.Maximize(sum(ctx.x.values()))
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    assert solver.Solve(ctx.model) == cp_model.OPTIMAL
    assert sum(solver.Value(var) for var in ctx.x.values()) == 1


def test_verify_reports_interval_overstaffing():
    p = _problem(
        shifts=[{"id": "day", "start": "08:00", "end": "16:00", "demand": 0}],
        employees=_employees(3),
        intervals=[{"weekday": 0, "start": "08:00", "end": "10:00", "agents_required": 1, "max_agents": 2}],
        days=1,
    )
    assignments = [
        Assignment("E1", date(2026, 12, 7), "day"),
        Assignment("E2", date(2026, 12, 7), "day"),
        Assignment("E3", date(2026, 12, 7), "day"),
    ]
    violations = verify_solution(p, assignments)
    assert len(violations) == 1
    violation = violations[0]
    assert violation.constraint_type == "coverage"
    assert "超出上限" in violation.message
    assert violation.details == {
        "date": "2026-12-07",
        "interval_start": "08:00",
        "interval_end": "10:00",
        "max_agents": 2,
        "assigned": 3,
    }


def test_zero_required_interval_cap_forbids_staffing():
    """agents_required=0 且 max_agents=0 的区间必须把该班次人数压到 0（导入零需求班次时使用）。"""
    from ortools.sat.python import cp_model

    p = _problem(
        shifts=[{"id": "day", "start": "08:00", "end": "16:00", "demand": 0}],
        employees=_employees(3),
        intervals=[{"weekday": 0, "start": "08:00", "end": "10:00", "agents_required": 0, "max_agents": 0}],
        days=1,
    )
    ctx = build_model(p)
    add_hard_constraints(ctx)
    ctx.model.Maximize(sum(ctx.x.values()))
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    assert solver.Solve(ctx.model) == cp_model.OPTIMAL
    assert sum(solver.Value(var) for var in ctx.x.values()) == 0


def test_interval_coverage_adds_one_constraint_per_distinct_covering_group():
    intervals = [
        {
            "weekday": 0,
            "start": f"{8 + k // 2:02d}:{30 * (k % 2):02d}",
            "end": f"{8 + (k + 1) // 2:02d}:{30 * ((k + 1) % 2):02d}",
            "agents_required": 2,
        }
        for k in range(16)
    ]
    p = _problem(
        shifts=[{"id": "day", "start": "08:00", "end": "16:00", "demand": 0}],
        employees=_employees(2),
        intervals=intervals,
        days=1,
    )
    ctx = build_model(p)
    before = len(ctx.model.Proto().constraints)
    add_hard_constraints(ctx)
    assert len(ctx.model.Proto().constraints) - before == 1
