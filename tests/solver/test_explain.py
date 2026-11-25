from ssa.constraints.dsl.templates import load_template
from ssa.solver.explain import explain
from ssa.solver.solve import solve


def test_explanation_lists_binding_coverage_and_costs():
    problem = load_template("call_center")
    result = solve(problem, time_limit_s=10)
    exp = explain(problem, result)
    assert "排班" in exp.summary
    assert exp.cost["total"] == result.metrics["cost"]
    assert exp.fairness["night_variance"] == result.metrics["night_variance"]
    # 所有时段正好满足需求时 coverage 是紧的
    assert any("覆盖" in b for b in exp.binding)
    assert set(exp.per_employee) == {e.id for e in problem.employees}


def test_infeasible_result_explains_failure_without_crashing():
    problem = load_template("call_center")
    for s in problem.shifts:
        s.demand = 999
    result = solve(problem, time_limit_s=3)
    exp = explain(problem, result)
    assert "不可行" in exp.summary
    assert exp.per_employee == {}
    assert exp.violations == []
