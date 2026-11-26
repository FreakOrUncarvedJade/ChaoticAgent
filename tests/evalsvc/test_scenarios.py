import pytest

from ssa.constraints.validators.semantics import validate_problem
from ssa.evalsvc.scenarios import ScenarioSpec, estimate_capacity, generate_scenario, generate_suite
from ssa.solver.solve import solve

TEMPLATES = ("call_center", "chain_store", "hospital")


def test_same_spec_is_deterministic():
    spec = ScenarioSpec(
        scenario_id="s1", template="call_center", size=20, seed=7, feasible=True, conflict=None
    )
    a, b = generate_scenario(spec), generate_scenario(spec)
    assert a.model_dump() == b.model_dump()


def test_feasible_scenario_actually_solvable():
    spec = ScenarioSpec(
        scenario_id="s2", template="call_center", size=20, seed=1, feasible=True, conflict=None
    )
    problem = generate_scenario(spec)
    assert validate_problem(problem).ok
    assert estimate_capacity(problem)["demand_hours"] <= estimate_capacity(problem)["capacity_hours"]
    assert solve(problem, time_limit_s=10).status in {"optimal", "feasible"}


def test_over_demand_is_rejected_by_precheck():
    spec = ScenarioSpec(
        scenario_id="s3", template="call_center", size=20, seed=1, feasible=False, conflict="over_demand"
    )
    assert validate_problem(generate_scenario(spec)).ok is False


def test_rest_conflict_is_infeasible_but_validates():
    spec = ScenarioSpec(
        scenario_id="s4", template="chain_store", size=20, seed=2, feasible=False, conflict="rest_conflict"
    )
    problem = generate_scenario(spec)
    assert validate_problem(problem).ok is True
    assert solve(problem, time_limit_s=10).status == "infeasible"


def test_suite_covers_three_templates_and_three_conflict_kinds():
    specs = generate_suite(templates=("call_center",), sizes=(20,), seeds=(1,))
    assert len(specs) == 4
    assert {s.conflict for s in specs} == {None, "over_demand", "skill_gap", "rest_conflict"}


def test_default_suite_is_108_unique_specs():
    specs = generate_suite()
    assert len(specs) == 108
    assert len({s.scenario_id for s in specs}) == 108


@pytest.mark.parametrize("template", TEMPLATES)
def test_over_demand_reports_only_capacity_error(template):
    spec = ScenarioSpec(
        scenario_id="od", template=template, size=20, seed=1, feasible=False, conflict="over_demand"
    )
    report = validate_problem(generate_scenario(spec))
    assert report.ok is False
    assert {i.code for i in report.issues if i.severity == "error"} == {"DEMAND_EXCEEDS_CAPACITY"}


@pytest.mark.parametrize("template", TEMPLATES)
def test_skill_gap_reports_only_skill_error(template):
    spec = ScenarioSpec(
        scenario_id="sg", template=template, size=20, seed=1, feasible=False, conflict="skill_gap"
    )
    report = validate_problem(generate_scenario(spec))
    assert report.ok is False
    assert {i.code for i in report.issues if i.severity == "error"} == {"SKILL_UNCOVERED"}


@pytest.mark.parametrize("template", TEMPLATES)
def test_rest_conflict_infeasible_on_every_template(template):
    spec = ScenarioSpec(
        scenario_id="rc", template=template, size=20, seed=1, feasible=False, conflict="rest_conflict"
    )
    problem = generate_scenario(spec)
    report = validate_problem(problem)
    assert report.ok is True
    assert not [i for i in report.issues if i.severity == "error"]
    assert estimate_capacity(problem)["demand_hours"] <= estimate_capacity(problem)["capacity_hours"]
    assert solve(problem, time_limit_s=10).status == "infeasible"
