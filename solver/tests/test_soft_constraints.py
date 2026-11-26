"""INRC-II 风格软约束：契约用覆盖缺口/连续天数/周末/班次数进入加权目标。

测试用“覆盖需求固定每天的排班”来锁死可行域，再断言目标值的分项贡献。
单位分为 objective.SOFT_SCALE（100）× 约束权重。
"""

from constraints.dsl.models import ScheduleProblem
from solver.solve import solve


def _problem(*, days, constraints, shifts=None, employees=None, intervals=None):
    return ScheduleProblem.model_validate(
        {
            "template": "call_center",
            "horizon": {"start": "2026-12-07", "days": days},
            "shifts": shifts or [{"id": "day", "start": "08:00", "end": "16:00", "demand": 0}],
            "employees": employees
            or [{"id": "A", "skills": ["L1"], "hourly_cost": 0, "max_weekly_hours": 168}],
            "constraints": constraints,
            "demand_intervals": intervals or [],
        }
    )


def _soft(kind, **params):
    return {"type": kind, "level": "soft", "weight": 1, "params": params}


def test_consecutive_workdays_max_penalizes_long_run():
    p = _problem(
        days=4,
        constraints=[
            {"type": "coverage", "level": "hard"},
            _soft("consecutive_workdays", max=2),
        ],
        shifts=[{"id": "day", "start": "08:00", "end": "16:00", "demand": 1}],
    )
    result = solve(p, time_limit_s=5)
    assert result.status == "optimal"
    # 4 天连续工作，max=2 → 超出 2 天
    assert result.objective == 200
    assert result.metrics["objective_scales"]["soft"] == 100


def test_consecutive_workdays_min_penalizes_short_run():
    p = _problem(
        days=5,
        constraints=[
            {"type": "coverage", "level": "hard"},
            _soft("consecutive_workdays", min=3),
        ],
        shifts=[
            {
                "id": "day",
                "start": "08:00",
                "end": "16:00",
                "demand": 0,
                "demand_by_weekday": {1: 1, 2: 1},
            }
        ],
    )
    result = solve(p, time_limit_s=5)
    # 只在周二、周三上班且在周期中间结束 → 连续 2 天，min=3 缺 1 天
    assert result.objective == 100


def test_consecutive_workdays_min_uses_prior_run():
    shifts = [{"id": "day", "start": "08:00", "end": "16:00", "demand": 0, "demand_by_weekday": {0: 1}}]
    with_prior = solve(
        _problem(
            days=2,
            constraints=[
                {"type": "coverage", "level": "hard"},
                _soft("consecutive_workdays", min=3, prior_runs={"A": 1}),
            ],
            shifts=shifts,
        ),
        time_limit_s=5,
    )
    without_prior = solve(
        _problem(
            days=2,
            constraints=[
                {"type": "coverage", "level": "hard"},
                _soft("consecutive_workdays", min=3),
            ],
            shifts=shifts,
        ),
        time_limit_s=5,
    )
    # 历史已连续 1 天 + 当天 = 2 天，缺 1；没有历史时该 run 在周期起点是“开口”的，不计罚
    assert with_prior.objective == 100
    assert without_prior.objective == 0


def test_consecutive_days_off_min_penalizes_short_break():
    p = _problem(
        days=5,
        constraints=[
            {"type": "coverage", "level": "hard"},
            _soft("consecutive_days_off", min=2),
        ],
        shifts=[
            {
                "id": "day",
                "start": "08:00",
                "end": "16:00",
                "demand": 0,
                "demand_by_weekday": {1: 1, 3: 1},
            }
        ],
    )
    result = solve(p, time_limit_s=5)
    # 周三单独休一天（两侧都上班），min=2 缺 1；周一、周五的休息段在周期边界上开口，不计罚
    assert result.objective == 100


def test_consecutive_same_shift_max_penalizes_repeated_shift():
    p = _problem(
        days=3,
        constraints=[
            {"type": "coverage", "level": "hard"},
            _soft("consecutive_same_shift", max=2),
        ],
        shifts=[
            {"id": "night", "start": "20:00", "end": "04:00", "demand": 1},
            {"id": "day", "start": "08:00", "end": "16:00", "demand": 0},
        ],
    )
    result = solve(p, time_limit_s=5)
    # 连续 3 个夜班，max=2 → 超出 1
    assert result.objective == 100


def test_consecutive_same_shift_groups_shift_ids_as_one_type():
    """INRC-II 的班次类型被导入成多个技能克隆，连续计数必须按类型聚合。"""
    p = _problem(
        days=3,
        constraints=[
            {"type": "coverage", "level": "hard"},
            {
                "type": "consecutive_same_shift",
                "level": "soft",
                "weight": 1,
                "params": {"max": 2, "shift_ids": ["night_a", "night_b"]},
            },
        ],
        shifts=[
            {
                "id": "night_a",
                "start": "20:00",
                "end": "04:00",
                "demand": 0,
                "demand_by_weekday": {0: 1, 2: 1},
            },
            {
                "id": "night_b",
                "start": "20:00",
                "end": "04:00",
                "demand": 0,
                "demand_by_weekday": {1: 1},
            },
        ],
    )
    result = solve(p, time_limit_s=5)
    # nights 交替 a/b/a，按类型聚合后是连续 3 天，max=2 → 超出 1
    assert result.objective == 100


def test_count_bounds_penalize_excess_assignments():
    p = _problem(
        days=4,
        constraints=[{"type": "coverage", "level": "hard"}, _soft("count_bounds", max=3)],
        shifts=[{"id": "day", "start": "08:00", "end": "16:00", "demand": 1}],
    )
    assert solve(p, time_limit_s=5).objective == 100


def test_count_bounds_penalize_shortfall():
    p = _problem(
        days=4,
        constraints=[{"type": "coverage", "level": "hard"}, _soft("count_bounds", min=6)],
        shifts=[{"id": "day", "start": "08:00", "end": "16:00", "demand": 1}],
    )
    assert solve(p, time_limit_s=5).objective == 200


def test_complete_weekend_penalizes_single_weekend_day():
    p = _problem(
        days=7,
        constraints=[{"type": "coverage", "level": "hard"}, _soft("complete_weekend")],
        shifts=[
            {
                "id": "day",
                "start": "08:00",
                "end": "16:00",
                "demand": 0,
                "demand_by_weekday": {5: 1},
            }
        ],
    )
    assert solve(p, time_limit_s=5).objective == 100


def test_complete_weekend_satisfied_when_both_days_worked():
    p = _problem(
        days=7,
        constraints=[{"type": "coverage", "level": "hard"}, _soft("complete_weekend")],
        shifts=[
            {
                "id": "day",
                "start": "08:00",
                "end": "16:00",
                "demand": 0,
                "demand_by_weekday": {5: 1, 6: 1},
            }
        ],
    )
    assert solve(p, time_limit_s=5).objective == 0


def test_max_working_weekends_penalizes_extra_weekend():
    p = _problem(
        days=14,
        constraints=[{"type": "coverage", "level": "hard"}, _soft("max_working_weekends", max=1)],
        shifts=[
            {
                "id": "day",
                "start": "08:00",
                "end": "16:00",
                "demand": 0,
                "demand_by_weekday": {5: 1},
            }
        ],
    )
    result = solve(p, time_limit_s=5)
    # 两个周六都上班 → 2 个工作周末，max=1 超出 1
    assert result.objective == 100


def _interval_problem(*, extra=(), **interval):
    return _problem(
        days=1,
        constraints=[
            {"type": "coverage", "level": "hard", "params": {"source": "interval_demand"}},
            *extra,
        ],
        shifts=[{"id": "day", "start": "08:00", "end": "16:00", "demand": 0}],
        employees=[{"id": f"E{i}", "skills": ["L1"], "hourly_cost": 0} for i in range(1, 4)],
        intervals=[{"weekday": 0, "start": "08:00", "end": "16:00", "agents_required": 1, **interval}],
    )


def test_optimal_coverage_fills_to_optimal_headcount():
    p = _interval_problem(extra=[_soft("optimal_coverage")], optimal_agents=2, max_agents=2)
    result = solve(p, time_limit_s=5)
    assert len(result.assignments) == 2
    assert result.objective == 0


def test_optimal_coverage_absent_keeps_minimum_headcount():
    result = solve(_interval_problem(), time_limit_s=5)
    assert len(result.assignments) == 1


def test_optimal_coverage_penalizes_shortfall():
    # 只有 3 名员工，最优人数 4 不可能满足 → 缺 1 人
    p = _interval_problem(extra=[_soft("optimal_coverage")], optimal_agents=4)
    result = solve(p, time_limit_s=5)
    assert len(result.assignments) == 3
    assert result.objective == 100
