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
