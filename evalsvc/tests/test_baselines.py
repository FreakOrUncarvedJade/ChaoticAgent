from datetime import date

from common.llm import MockLlm
from constraints.dsl.models import ScheduleProblem
from evalsvc.baselines import cp_sat_schedule, greedy_schedule, llm_schedule, run_baselines
from evalsvc.metrics import compute_metrics
from solver.model import Assignment


def problem(**overrides):
    data = {
        "template": "call_center",
        "horizon": {"start": "2026-12-07", "days": 2},
        "shifts": [{"id": "day", "start": "08:00", "end": "16:00", "demand": 1}],
        "employees": [
            {"id": "A", "skills": ["L1"], "hourly_cost": 10},
            {"id": "B", "skills": ["L1"], "hourly_cost": 30},
        ],
        "constraints": [{"type": "coverage", "level": "hard"}],
    }
    data.update(overrides)
    return ScheduleProblem.model_validate(data)


def test_greedy_covers_and_prefers_cheap():
    p = problem()
    assignments = greedy_schedule(p)
    assert len(assignments) == 2
    assert {a.employee_id for a in assignments} == {"A"}
    assert compute_metrics(p, assignments)["hard_violations"] == 0


def test_greedy_fills_in_fixed_shift_order_and_can_starve_coverage():
    p = problem(
        shifts=[
            {"id": "evening", "start": "16:00", "end": "00:00", "demand": 1},
            {"id": "morning", "start": "08:00", "end": "16:00", "demand": 1},
        ],
        employees=[{"id": "A", "skills": ["L1"], "max_weekly_hours": 60}],
        constraints=[
            {"type": "coverage", "level": "hard"},
            {"type": "rest_between_shifts", "level": "hard", "params": {"min_hours": 11}},
        ],
    )
    assignments = greedy_schedule(p)
    metrics = compute_metrics(p, assignments)
    assert metrics["hard_violations"] > 0
    assert metrics["violation_types"] == {"coverage": 2}


def test_greedy_ignores_rest_and_produces_rest_violation():
    p = problem(
        shifts=[{"id": "long", "start": "00:00", "end": "16:00", "demand": 1}],
        employees=[{"id": "A", "skills": ["L1"], "max_weekly_hours": 60}],
        constraints=[
            {"type": "coverage", "level": "hard"},
            {"type": "rest_between_shifts", "level": "hard", "params": {"min_hours": 11}},
        ],
    )
    assignments = greedy_schedule(p)
    assert len(assignments) == 2
    metrics = compute_metrics(p, assignments)
    assert metrics["violation_types"].get("rest_between_shifts", 0) > 0
    assert metrics["coverage_shortfall"] == 0


def test_cp_sat_has_zero_hard_violations():
    p = problem()
    assignments = cp_sat_schedule(p, time_limit_s=5)
    assert len(assignments) == 2
    assert compute_metrics(p, assignments)["hard_violations"] == 0


def test_llm_baseline_drops_invalid_references():
    llm = MockLlm(
        {
            "assignments": [
                {"employee_id": "A", "date": "2026-12-07", "shift_id": "day"},
                {"employee_id": "GHOST", "date": "2026-12-07", "shift_id": "day"},
                {"employee_id": "B", "date": "2026-12-09", "shift_id": "day"},
            ]
        }
    )
    assignments = llm_schedule(problem(), llm)
    assert len(assignments) == 1


def test_run_baselines_returns_one_row_per_method():
    rows = run_baselines(problem(), llm=MockLlm({"assignments": []}), time_limit_s=5)
    assert {r["method"] for r in rows} == {"greedy", "cp_sat", "llm_direct"}
    for row in rows:
        assert "hard_violations" in row


def test_run_baselines_without_llm_returns_two_rows():
    rows = run_baselines(problem(), time_limit_s=5)
    assert {r["method"] for r in rows} == {"greedy", "cp_sat"}


def test_metrics_scores_unknown_references_instead_of_crashing():
    p = problem()
    metrics = compute_metrics(p, [Assignment("GHOST", date(2026, 12, 7), "day")])
    assert metrics["invalid_references"] == 1
    assert metrics["violation_types"]["reference"] == 1
    assert metrics["cost"] == 0.0
    assert metrics["hard_violations"] == sum(metrics["violation_types"].values())

    out_of_horizon = compute_metrics(p, [Assignment("A", date(2026, 12, 9), "day")])
    assert out_of_horizon["invalid_references"] == 1
    assert out_of_horizon["cost"] == 0.0
    assert out_of_horizon["violation_types"]["reference"] == 1


def test_greedy_hours_round_to_hundredth_like_solver():
    # 班次时间必须对齐 30 分钟网格；求解器按 0.01 小时整数计工时（2.5h → 250，
    # 3 班 = 750 > 600 上限），greedy 必须一致。
    base = {
        "horizon": {"start": "2026-12-07", "days": 3},
        "employees": [{"id": "A", "skills": ["L1"], "hourly_cost": 10, "max_weekly_hours": 6}],
    }
    long_shift = problem(shifts=[{"id": "short", "start": "00:00", "end": "02:30", "demand": 1}], **base)
    assert len(greedy_schedule(long_shift)) == 2
    exact_shift = problem(shifts=[{"id": "short", "start": "00:00", "end": "02:00", "demand": 1}], **base)
    assert len(greedy_schedule(exact_shift)) == 3
