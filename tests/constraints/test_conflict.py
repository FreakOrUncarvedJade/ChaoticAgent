import pytest

from ssa.constraints.conflict import describe_conflict, minimize_conflict, precheck
from ssa.constraints.dsl.templates import load_template


def test_precheck_flags_over_demand():
    p = load_template("call_center").model_copy(deep=True)
    for s in p.shifts:
        s.demand = 40
    verdict = precheck(p)
    assert verdict.feasible is False
    assert "DEMAND_EXCEEDS_CAPACITY" in verdict.precheck_codes


def test_minimize_conflict_returns_irreducible_pair():
    p = load_template("call_center").model_copy(deep=True)
    # 只保留两条互相打架的约束：覆盖 + 12h 休息（夜班 00-08 与早班 08-16 之间只有 0h）
    p.constraints = [
        c for c in p.constraints if c.type in {"coverage", "rest_between_shifts"}
    ]
    p.constraints[1].params["min_hours"] = 12

    def fake_solve(candidate) -> bool:
        types = {c.type for c in candidate.constraints}
        # 两条同时存在 -> 不可行；去掉任一条 -> 可行
        return not {"coverage", "rest_between_shifts"} <= types

    result = minimize_conflict(p, fake_solve)
    assert sorted(result.indices) == [0, 1]
    assert result.solver_calls <= 4


def test_minimize_conflict_notes_budget_exhaustion():
    p = load_template("call_center").model_copy(deep=True)

    def always_infeasible(_candidate) -> bool:
        return False

    result = minimize_conflict(p, always_infeasible, max_checks=3)
    assert result.solver_calls == 3
    assert "预算" in result.note or "未收敛" in result.note


def test_describe_conflict_is_chinese_and_mentions_types():
    p = load_template("call_center")
    lines = describe_conflict(p, [0, 1])
    assert len(lines) == 2
    assert all(isinstance(x, str) for x in lines)
    assert any("覆盖" in x for x in lines)


def test_minimize_conflict_drops_irrelevant_constraint():
    p = load_template("call_center").model_copy(deep=True)
    p.constraints = [
        c for c in p.constraints if c.type in {"coverage", "rest_between_shifts", "fairness"}
    ]
    assert [c.type for c in p.constraints] == ["coverage", "rest_between_shifts", "fairness"]

    def fake_solve(candidate) -> bool:
        types = {c.type for c in candidate.constraints}
        return not {"coverage", "rest_between_shifts"} <= types

    result = minimize_conflict(p, fake_solve)
    assert result.indices == [0, 1]
    assert result.note == ""


def test_minimize_conflict_reports_feasible_problem():
    p = load_template("call_center").model_copy(deep=True)

    def fake_solve(_candidate) -> bool:
        return True

    result = minimize_conflict(p, fake_solve)
    assert result.indices == []
    assert result.solver_calls == 1
    assert "可行" in result.note


def test_minimize_conflict_reports_data_infeasible():
    p = load_template("call_center").model_copy(deep=True)
    p.constraints = []

    def fake_solve(_candidate) -> bool:
        return False

    result = minimize_conflict(p, fake_solve)
    assert result.indices == []
    assert "数据层面" in result.note


def test_minimize_conflict_reports_data_infeasible_after_deleting_all():
    p = load_template("call_center").model_copy(deep=True)
    p.constraints = [c for c in p.constraints if c.type in {"coverage", "rest_between_shifts"}]
    assert len(p.constraints) == 2

    def always_infeasible(_candidate) -> bool:
        return False

    result = minimize_conflict(p, always_infeasible)
    assert result.indices == []
    assert "数据层面" in result.note


def test_minimize_conflict_rejects_non_positive_budget():
    p = load_template("call_center").model_copy(deep=True)

    def fake_solve(_candidate) -> bool:
        return False

    with pytest.raises(ValueError):
        minimize_conflict(p, fake_solve, max_checks=0)


def test_describe_conflict_rejects_out_of_range_index():
    p = load_template("call_center")
    with pytest.raises(ValueError):
        describe_conflict(p, [-1])
    with pytest.raises(ValueError):
        describe_conflict(p, [999])
