from datetime import date

from constraints.dsl.models import ScheduleProblem
from solver.model import Assignment
from solver.objective import ObjectiveWeights
from solver.solve import solve


def _problem(*, e1_cost: float = 20, e2_cost: float = 20) -> ScheduleProblem:
    return ScheduleProblem.model_validate(
        {
            "template": "call_center",
            "horizon": {"start": "2026-12-07", "days": 1},
            "shifts": [{"id": "day", "start": "08:00", "end": "16:00", "demand": 1}],
            "employees": [
                {"id": "E1", "skills": [], "hourly_cost": e1_cost, "max_weekly_hours": 40},
                {"id": "E2", "skills": [], "hourly_cost": e2_cost, "max_weekly_hours": 40},
            ],
            "constraints": [{"type": "coverage", "level": "hard"}],
        }
    )


def _assignment(employee_id: str) -> Assignment:
    return Assignment(employee_id=employee_id, date=date(2026, 12, 7), shift_id="day")


def test_reference_keeps_unchanged_assignment():
    """两人成本相同时，参考表里排了 E2，稳定性目标应保留 E2 而不是随便换人。"""
    result = solve(_problem(), reference=[_assignment("E2")], time_limit_s=5)
    assert result.status in {"optimal", "feasible"}
    assert result.assignments == [_assignment("E2")]
    assert result.metrics["changed_assignments"] == 0
    assert result.metrics["reference_assignments"] == 1


def test_stability_can_be_disabled_for_ablation():
    """关闭稳定性时，即使参考表排了更贵的 E1，也会回到成本最优的 E2。"""
    problem = _problem(e1_cost=30, e2_cost=20)
    off = solve(
        problem, reference=[_assignment("E1")], weights=ObjectiveWeights(stability=0.0), time_limit_s=5
    )
    assert off.assignments == [_assignment("E2")]
    # 汉明距离按对称差计：撤掉 1 个旧班 + 新增 1 个新班 = 2
    assert off.metrics["changed_assignments"] == 2


def test_stability_trades_small_cost_for_fewer_changes():
    """成本差小于一次改动罚分时，稳定性目标保留参考表，代价略高。"""
    problem = _problem(e1_cost=20.5, e2_cost=20)
    result = solve(problem, reference=[_assignment("E1")], time_limit_s=5)
    assert result.assignments == [_assignment("E1")]
    assert result.metrics["changed_assignments"] == 0
    assert result.metrics["cost"] > solve(problem, time_limit_s=5).metrics["cost"]
