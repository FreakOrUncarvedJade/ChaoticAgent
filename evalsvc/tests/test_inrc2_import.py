from datetime import date
from pathlib import Path

import pytest

from constraints.validators.semantics import validate_problem
from evalsvc.importers.inrc2 import (
    load_inrc2,
    parse_scenario,
    to_schedule_problem,
)
from solver.solve import solve

FIXTURE = Path(__file__).parent / "fixtures" / "inrc2"
START = date(2026, 12, 7)  # 周一


def _problem():
    return to_schedule_problem(load_inrc2(FIXTURE), start=START)


def test_parse_scenario_contracts_and_successions():
    instance = load_inrc2(FIXTURE)
    scenario = instance.scenario
    assert (scenario.name, scenario.weeks) == ("t001w2", 2)
    assert scenario.skills == ("Nurse", "HeadNurse")
    assert [s.id for s in scenario.shift_types] == ["Early", "Late", "Night"]
    assert scenario.forbidden["Night"] == ("Early", "Late")
    assert scenario.contracts["FullTime"].assign_max == 6
    assert scenario.contracts["FullTime"].complete_weekends is True
    assert scenario.contracts["PartTime"].complete_weekends is False
    assert [n.id for n in scenario.nurses] == ["N1", "N2"]


def test_parse_history_and_requests():
    instance = load_inrc2(FIXTURE)
    assert instance.history["N1"].last_shift_type == "Night"
    assert instance.history["N1"].consecutive_working_days == 3
    assert instance.history["N2"].last_shift_type is None
    assert len(instance.weeks) == 2
    requests = {(r.nurse, r.shift_type, r.weekday) for r in instance.weeks[0].requests}
    assert requests == {("N2", None, 3), ("N1", "Night", 5)}


def test_mapping_clones_shifts_per_skill():
    p = _problem()
    assert p.template == "inrc2"
    assert p.horizon.days == 14
    assert {s.id for s in p.shifts} == {
        f"{shift}_{skill}" for shift in ("Early", "Late", "Night") for skill in ("Nurse", "HeadNurse")
    }
    early = p.shift_by_id("Early_HeadNurse")
    assert (early.start, early.end, early.required_skills) == ("07:00", "15:00", ["HeadNurse"])
    night = p.shift_by_id("Night_Nurse")
    assert (night.start, night.end) == ("23:00", "07:00")
    assert all(e.hourly_cost == 0 for e in p.employees)


def test_requirements_become_skill_scoped_intervals():
    p = _problem()
    monday = [i for i in p.demand_intervals if i.date == START and i.start == "07:00"]
    assert [(i.skill, i.agents_required, i.optimal_agents) for i in monday] == [("Nurse", 1, None)]
    # Night 跨零点：当天 23:00-24:00 与次日 00:00-07:00 两段，都只统计 Nurse 资质
    head = [i for i in p.demand_intervals if i.date == date(2026, 12, 9) and i.start == "23:00"]
    tail = [i for i in p.demand_intervals if i.date == date(2026, 12, 10) and i.start == "00:00"]
    assert [(i.skill, i.end, i.agents_required) for i in head] == [("Nurse", "00:00", 1)]
    assert [(i.skill, i.end, i.agents_required) for i in tail] == [("Nurse", "07:00", 1)]
    # 第二周周一 Early/Nurse 的 Optimal 高于 Minimum，走软目标
    monday2 = [
        i
        for i in p.demand_intervals
        if i.date == date(2026, 12, 14) and i.start == "07:00" and i.skill == "Nurse"
    ]
    assert [(i.agents_required, i.optimal_agents) for i in monday2] == [(1, 2)]


def test_requests_become_dated_avoid_preferences():
    p = _problem()
    n2 = next(e for e in p.employees if e.id == "N2")
    n1 = next(e for e in p.employees if e.id == "N1")
    assert n2.preferences.avoid_dates == [date(2026, 12, 10)]
    assert [(d.date, d.shift_id) for d in n1.preferences.avoid_date_shifts] == [
        (date(2026, 12, 12), "Night_Nurse"),
        (date(2026, 12, 12), "Night_HeadNurse"),
    ]


def test_history_produces_prior_assignment():
    p = _problem()
    assert [(a.employee_id, a.date, a.shift_id) for a in p.prior_assignments] == [
        ("N1", date(2026, 12, 6), "Night_Nurse")
    ]


def test_constraints_cover_all_inrc2_rule_groups():
    p = _problem()
    by_type = {}
    for c in p.constraints:
        by_type.setdefault(c.type, []).append(c)
    assert by_type["coverage"][0].level == "hard"
    assert by_type["coverage"][0].params["source"] == "interval_demand"
    assert by_type["optimal_coverage"][0].weight == 30
    assert by_type["preference_satisfaction"][0].weight == 10

    succession = by_type["forbidden_successions"][0]
    assert succession.level == "hard"
    assert ["Night_Nurse", "Early_HeadNurse"] in succession.params["pairs"]
    assert ["Late_HeadNurse", "Early_Nurse"] in succession.params["pairs"]

    counts = [c for c in by_type["count_bounds"] if "N1" in c.params["employee_ids"]]
    assert [(c.weight, c.params["min"], c.params["max"]) for c in counts] == [(20, 4, 6)]

    workdays = {
        tuple(c.params["employee_ids"]): c.params["prior_runs"] for c in by_type["consecutive_workdays"]
    }
    assert workdays[("N1",)] == {"N1": 3}
    assert workdays[("N2",)] == {"N2": 0}
    off = {tuple(c.params["employee_ids"]): c.params["prior_runs"] for c in by_type["consecutive_days_off"]}
    assert off[("N1",)] == {"N1": 0}
    assert off[("N2",)] == {"N2": 2}

    same = {tuple(c.params["shift_ids"]): c for c in by_type["consecutive_same_shift"]}
    assert same[("Night_Nurse", "Night_HeadNurse")].params["prior_runs"] == {"N1": 1}
    assert same[("Early_Nurse", "Early_HeadNurse")].params["prior_runs"] == {}

    weekends = by_type["max_working_weekends"][0]
    assert weekends.params["max"] == 1
    # 只有完整周末为 1 的合同才生成完整周末约束（FullTime = N1）
    complete = by_type["complete_weekend"]
    assert [c.params["employee_ids"] for c in complete] == [["N1"]]


def test_fixture_validates_and_solves_without_hard_violations():
    p = _problem()
    report = validate_problem(p)
    assert report.ok, [i.message for i in report.issues]
    result = solve(p, time_limit_s=20)
    assert result.status in {"optimal", "feasible"}
    assert result.violations == []
    assert result.assignments


def test_parse_rejects_unknown_shift_type():
    xml = """\
<Scenario Id="x"><NumberOfWeeks>1</NumberOfWeeks>
  <Skills><Skill>Nurse</Skill></Skills>
  <ShiftTypes><ShiftType Id="Evening">
    <NumberOfConsecutiveAssignments><Minimum>1</Minimum><Maximum>2</Maximum></NumberOfConsecutiveAssignments>
  </ShiftType></ShiftTypes>
  <ForbiddenShiftTypeSuccessions/>
  <Contracts><Contract Id="C">
    <NumberOfAssignments><Minimum>1</Minimum><Maximum>2</Maximum></NumberOfAssignments>
    <ConsecutiveWorkingDays><Minimum>1</Minimum><Maximum>2</Maximum></ConsecutiveWorkingDays>
    <ConsecutiveDaysOff><Minimum>1</Minimum><Maximum>2</Maximum></ConsecutiveDaysOff>
    <MaximumNumberOfWorkingWeekends>1</MaximumNumberOfWorkingWeekends>
    <CompleteWeekends>0</CompleteWeekends>
  </Contract></Contracts>
  <Nurses><Nurse Id="A"><Contract>C</Contract><Skills><Skill>Nurse</Skill></Skills></Nurse></Nurses>
</Scenario>
"""
    with pytest.raises(ValueError, match="不支持的班次类型"):
        parse_scenario(xml)
