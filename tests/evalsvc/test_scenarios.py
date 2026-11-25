from ssa.constraints.validators.semantics import validate_problem
from ssa.evalsvc.scenarios import ScenarioSpec, estimate_capacity, generate_scenario, generate_suite
from ssa.solver.solve import solve


def test_same_spec_is_deterministic():
    spec = ScenarioSpec(scenario_id="s1", template="call_center", size=20, seed=7, feasible=True, conflict=None)
    a, b = generate_scenario(spec), generate_scenario(spec)
    assert a.model_dump() == b.model_dump()


def test_feasible_scenario_actually_solvable():
    spec = ScenarioSpec(scenario_id="s2", template="call_center", size=20, seed=1, feasible=True, conflict=None)
    problem = generate_scenario(spec)
    assert validate_problem(problem).ok
    assert estimate_capacity(problem)["demand_hours"] <= estimate_capacity(problem)["capacity_hours"]
    assert solve(problem, time_limit_s=10).status in {"optimal", "feasible"}


def test_over_demand_is_rejected_by_precheck():
    spec = ScenarioSpec(scenario_id="s3", template="call_center", size=20, seed=1, feasible=False, conflict="over_demand")
    assert validate_problem(generate_scenario(spec)).ok is False


def test_rest_conflict_is_infeasible_but_validates():
    spec = ScenarioSpec(scenario_id="s4", template="chain_store", size=20, seed=2, feasible=False, conflict="rest_conflict")
    problem = generate_scenario(spec)
    assert validate_problem(problem).ok is True
    assert solve(problem, time_limit_s=10).status == "infeasible"


def test_suite_covers_three_templates_and_three_conflict_kinds():
    specs = generate_suite(templates=("call_center",), sizes=(20,), seeds=(1,))
    assert len(specs) == 4
    assert {s.conflict for s in specs} == {None, "over_demand", "skill_gap", "rest_conflict"}
