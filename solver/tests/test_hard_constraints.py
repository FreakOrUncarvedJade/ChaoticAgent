from collections import Counter
from datetime import date

from constraints.dsl.models import ScheduleProblem
from solver.model import Assignment, build_model
from solver.solve import solve


def tiny_problem(**overrides) -> ScheduleProblem:
    data = {
        "template": "call_center",
        "horizon": {"start": "2026-12-07", "days": 2},
        "shifts": [{"id": "day", "start": "08:00", "end": "16:00", "demand": 1}],
        "employees": [{"id": "E1", "skills": ["L1"], "max_weekly_hours": 40}],
        "constraints": [{"type": "coverage", "level": "hard"}],
    }
    data.update(overrides)
    return ScheduleProblem.model_validate(data)


def test_coverage_is_met_every_day():
    result = solve(tiny_problem(), time_limit_s=5)
    assert result.status in {"optimal", "feasible"}
    days = {a.date for a in result.assignments}
    assert days == {date(2026, 12, 7), date(2026, 12, 8)}
    assert result.violations == []


def test_unavailable_employee_is_never_assigned():
    p = tiny_problem(employees=[{"id": "E1", "skills": ["L1"], "unavailable": ["2026-12-07"]}])
    result = solve(p, time_limit_s=5)
    assert result.status == "infeasible"
    assert result.assignments == []


def test_skill_gap_is_filtered_when_employee_lacks_skill():
    p = tiny_problem(
        shifts=[{"id": "icu", "start": "08:00", "end": "20:00", "demand": 1, "required_skills": ["ICU"]}],
        employees=[{"id": "E1", "skills": ["RN"]}],
    )
    assert solve(p, time_limit_s=5).status == "infeasible"


def _staggered_rest_problem(min_hours: float) -> ScheduleProblem:
    """单人错峰需求：周一晚班、周二早班，其余班次当天需求为 0，休息间隔成为唯一变量。"""
    return tiny_problem(
        horizon={"start": "2026-12-07", "days": 2},
        shifts=[
            {"id": "evening", "start": "16:00", "end": "00:00", "demand": 1, "demand_by_weekday": {"1": 0}},
            {"id": "morning", "start": "08:00", "end": "16:00", "demand": 1, "demand_by_weekday": {"0": 0}},
        ],
        employees=[{"id": "E1", "skills": ["L1"], "max_weekly_hours": 40}],
        constraints=[
            {"type": "coverage", "level": "hard"},
            {"type": "rest_between_shifts", "level": "hard", "params": {"min_hours": min_hours}},
            {"type": "max_one_shift_per_day", "level": "hard"},
        ],
    )


def test_eleven_hour_rest_blocks_evening_then_morning():
    assert solve(_staggered_rest_problem(11), time_limit_s=5).status == "infeasible"


def test_eight_hour_rest_allows_evening_then_morning():
    assert solve(_staggered_rest_problem(8), time_limit_s=5).status in {"optimal", "feasible"}


def _prior_problem(prior, *, min_rest=None, max_days=None, days=1, morning_weekday0=1):
    constraints = [{"type": "coverage", "level": "hard"}]
    if min_rest is not None:
        constraints.append(
            {"type": "rest_between_shifts", "level": "hard", "params": {"min_hours": min_rest}}
        )
    if max_days is not None:
        constraints.append(
            {"type": "max_consecutive_days", "level": "hard", "params": {"max_days": max_days}}
        )
    return tiny_problem(
        horizon={"start": "2026-12-07", "days": days},
        shifts=[
            {
                "id": "morning",
                "start": "08:00",
                "end": "16:00",
                "demand": 1,
                "demand_by_weekday": {"0": morning_weekday0},
            },
            {"id": "evening", "start": "16:00", "end": "00:00", "demand": 0},
        ],
        employees=[{"id": "E1", "skills": ["L1"], "max_weekly_hours": 60}],
        constraints=constraints,
        prior_assignments=prior,
    )


def test_prior_evening_blocks_horizon_morning_under_eleven_hour_rest():
    p = _prior_problem(
        [{"employee_id": "E1", "date": "2026-12-06", "shift_id": "evening"}],
        min_rest=11,
    )
    assert solve(p, time_limit_s=5).status == "infeasible"


def test_prior_evening_allows_horizon_morning_under_eight_hour_rest():
    p = _prior_problem(
        [{"employee_id": "E1", "date": "2026-12-06", "shift_id": "evening"}],
        min_rest=8,
    )
    result = solve(p, time_limit_s=5)
    assert result.status in {"optimal", "feasible"}
    assert result.assignments == [Assignment("E1", date(2026, 12, 7), "morning")]
    assert result.violations == []


def test_prior_consecutive_run_forces_day_off_at_horizon_start():
    p = _prior_problem(
        [
            {"employee_id": "E1", "date": "2026-12-05", "shift_id": "morning"},
            {"employee_id": "E1", "date": "2026-12-06", "shift_id": "morning"},
        ],
        max_days=2,
    )
    assert solve(p, time_limit_s=5).status == "infeasible"


def test_prior_consecutive_run_allows_work_after_a_day_off():
    p = _prior_problem(
        [
            {"employee_id": "E1", "date": "2026-12-05", "shift_id": "morning"},
            {"employee_id": "E1", "date": "2026-12-06", "shift_id": "morning"},
        ],
        max_days=2,
        days=2,
        morning_weekday0=0,
    )
    result = solve(p, time_limit_s=5)
    assert result.status in {"optimal", "feasible"}
    assert [a.date for a in result.assignments] == [date(2026, 12, 8)]
    assert result.violations == []


def test_max_consecutive_days_limits_window():
    p = tiny_problem(
        horizon={"start": "2026-12-07", "days": 4},
        employees=[{"id": "E1", "skills": ["L1"], "max_weekly_hours": 60}],
        constraints=[
            {"type": "coverage", "level": "hard"},
            {"type": "max_consecutive_days", "level": "hard", "params": {"max_days": 2}},
        ],
    )
    result = solve(p, time_limit_s=5)
    assert result.status == "infeasible"


def test_rest_constraint_spans_non_adjacent_days():
    p = tiny_problem(
        horizon={"start": "2026-12-07", "days": 3},
        shifts=[
            {
                "id": "evening",
                "start": "16:00",
                "end": "00:00",
                "demand": 1,
                "demand_by_weekday": {"1": 0},
            }
        ],
        employees=[{"id": "E1", "skills": ["L1"], "max_weekly_hours": 60}],
        constraints=[
            {"type": "coverage", "level": "hard"},
            {"type": "rest_between_shifts", "level": "hard", "params": {"min_hours": 48}},
            {"type": "max_one_shift_per_day", "level": "hard"},
        ],
    )
    assert solve(p, time_limit_s=5).status == "infeasible"


def test_min_weekly_hours_without_any_variable_is_infeasible():
    p = tiny_problem(
        employees=[{"id": "unavailable", "skills": ["L1"], "unavailable": ["2026-12-07", "2026-12-08"]}],
        constraints=[{"type": "min_weekly_hours", "level": "hard", "params": {"hours": 40}}],
    )
    assert solve(p, time_limit_s=5).status == "infeasible"


def test_weekly_hours_cap_is_enforced():
    p = tiny_problem(employees=[{"id": "E1", "skills": ["L1"], "max_weekly_hours": 8}])
    assert solve(p, time_limit_s=5).status == "infeasible"


def test_required_day_off_blocks_coverage():
    p = tiny_problem(
        constraints=[
            {"type": "coverage", "level": "hard"},
            {"type": "required_day_off", "level": "hard", "params": {"days": [0]}},
        ]
    )
    assert solve(p, time_limit_s=5).status == "infeasible"


def test_zero_demand_shift_assigns_nobody():
    p = tiny_problem(shifts=[{"id": "day", "start": "08:00", "end": "16:00", "demand": 0}])
    result = solve(p, time_limit_s=5)
    assert result.status in {"optimal", "feasible"}
    assert result.assignments == []


def test_variable_index_covers_allowed_pairs_only():
    p = tiny_problem()
    ctx = build_model(p)
    assert ("E1", date(2026, 12, 7), "day") in ctx.x
    assert len(ctx.x) == 2


def test_coverage_min_by_shift_raises_daily_headcount():
    employees = [{"id": f"E{i}", "skills": ["L1"], "max_weekly_hours": 40} for i in range(1, 5)]
    p = tiny_problem(
        employees=employees,
        constraints=[{"type": "coverage", "level": "hard", "params": {"min_by_shift": {"day": 2}}}],
    )
    result = solve(p, time_limit_s=5)
    assert result.status in {"optimal", "feasible"}
    per_day = Counter(a.date for a in result.assignments)
    assert per_day[date(2026, 12, 7)] == 2
    assert per_day[date(2026, 12, 8)] == 2


def _succession_shifts():
    return [
        {"id": "morning", "start": "08:00", "end": "16:00", "demand": 1, "demand_by_weekday": {"1": 0}},
        {"id": "evening", "start": "16:00", "end": "00:00", "demand": 1, "demand_by_weekday": {"0": 0}},
    ]


def test_forbidden_succession_blocks_adjacent_shifts():
    allowed = tiny_problem(
        horizon={"start": "2026-12-07", "days": 2},
        shifts=_succession_shifts(),
        employees=[{"id": "E1", "skills": ["L1"], "max_weekly_hours": 60}],
        constraints=[{"type": "coverage", "level": "hard"}],
    )
    assert solve(allowed, time_limit_s=5).status in {"optimal", "feasible"}
    blocked = tiny_problem(
        horizon={"start": "2026-12-07", "days": 2},
        shifts=_succession_shifts(),
        employees=[{"id": "E1", "skills": ["L1"], "max_weekly_hours": 60}],
        constraints=[
            {"type": "coverage", "level": "hard"},
            {
                "type": "forbidden_successions",
                "level": "hard",
                "params": {"pairs": [["morning", "evening"]]},
            },
        ],
    )
    assert solve(blocked, time_limit_s=5).status == "infeasible"


def test_forbidden_succession_applies_across_horizon_start():
    p = tiny_problem(
        horizon={"start": "2026-12-07", "days": 1},
        shifts=[
            {"id": "morning", "start": "08:00", "end": "16:00", "demand": 0},
            {"id": "evening", "start": "16:00", "end": "00:00", "demand": 1},
        ],
        employees=[{"id": "E1", "skills": ["L1"], "max_weekly_hours": 60}],
        constraints=[
            {"type": "coverage", "level": "hard"},
            {
                "type": "forbidden_successions",
                "level": "hard",
                "params": {"pairs": [["morning", "evening"]]},
            },
        ],
        prior_assignments=[{"employee_id": "E1", "date": "2026-12-06", "shift_id": "morning"}],
    )
    assert solve(p, time_limit_s=5).status == "infeasible"


def test_coverage_min_below_template_demand_does_not_lower_it():
    employees = [{"id": f"E{i}", "skills": ["L1"], "max_weekly_hours": 40} for i in range(1, 5)]
    p = tiny_problem(
        shifts=[{"id": "day", "start": "08:00", "end": "16:00", "demand": 3}],
        employees=employees,
        constraints=[{"type": "coverage", "level": "hard", "params": {"min_by_shift": {"day": 1}}}],
    )
    result = solve(p, time_limit_s=5)
    assert result.status in {"optimal", "feasible"}
    assert Counter(a.date for a in result.assignments)[date(2026, 12, 7)] == 3
