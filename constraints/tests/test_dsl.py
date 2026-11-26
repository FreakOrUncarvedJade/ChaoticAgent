from datetime import date

import pytest
from pydantic import ValidationError as PydanticValidationError

from constraints.dsl.models import Constraint, Employee, Horizon, ScheduleProblem, Shift, shift_hours
from constraints.dsl.templates import load_template
from constraints.validators.semantics import validate_problem


def test_all_templates_load_and_have_employees_and_constraints():
    for name in ("call_center", "chain_store", "hospital"):
        p = load_template(name)
        assert p.template == name
        assert len(p.employees) >= 8
        assert len(p.shifts) >= 2
        assert any(c.level == "hard" for c in p.constraints)
        assert any(c.level == "soft" for c in p.constraints)


def test_overnight_shift_hours_are_positive():
    p = load_template("call_center")
    evening = p.shift_by_id("evening")  # 16:00-00:00，跨零点
    assert evening.end <= evening.start
    assert shift_hours(evening) == 8.0


def test_horizon_supports_up_to_eight_weeks():
    assert Horizon(start=date(2026, 12, 7), days=56).days == 56
    with pytest.raises(ValueError):
        Horizon(start=date(2026, 12, 7), days=57)


def test_horizon_days_must_be_positive():
    with pytest.raises(ValueError):
        Horizon(start=date(2026, 12, 7), days=0)


def test_band_params_reject_inverted_band():
    with pytest.raises(PydanticValidationError):
        Constraint(type="consecutive_workdays", level="soft", params={"min": 5, "max": 3})


def test_band_params_reject_negative_prior_runs():
    with pytest.raises(PydanticValidationError):
        Constraint(type="consecutive_days_off", level="soft", params={"prior_runs": {"E1": -1}})


def test_weekend_params_reject_invalid_days():
    with pytest.raises(PydanticValidationError):
        Constraint(type="complete_weekend", level="soft", params={"days": [5]})


def test_preferences_wanted_fields_default_to_empty():
    emp = Employee(id="E1", skills=["L1"])
    assert emp.preferences.wanted_shifts == []
    assert emp.preferences.wanted_dates == []


def test_preferences_accept_wanted_shifts_and_dates():
    emp = Employee(
        id="E1",
        skills=["L1"],
        preferences={"wanted_shifts": ["night"], "wanted_dates": ["2026-12-08"]},
    )
    assert emp.preferences.wanted_shifts == ["night"]
    assert emp.preferences.wanted_dates == [date(2026, 12, 8)]


def _prior_problem(prior_assignments):
    return ScheduleProblem.model_validate(
        {
            "template": "call_center",
            "horizon": {"start": "2026-12-07", "days": 1},
            "shifts": [{"id": "day", "start": "08:00", "end": "16:00", "demand": 1}],
            "employees": [{"id": "E1", "skills": ["L1"]}],
            "constraints": [{"type": "coverage", "level": "hard"}],
            "prior_assignments": prior_assignments,
        }
    )


def test_prior_assignments_default_to_empty_and_parse_dates():
    assert _prior_problem([]).prior_assignments == []
    p = _prior_problem([{"employee_id": "E1", "date": "2026-12-06", "shift_id": "day"}])
    assert p.prior_assignments[0].employee_id == "E1"
    assert p.prior_assignments[0].date == date(2026, 12, 6)
    assert p.prior_assignments[0].shift_id == "day"


def test_prior_assignment_unknown_employee_is_error():
    p = _prior_problem([{"employee_id": "GHOST", "date": "2026-12-06", "shift_id": "day"}])
    report = validate_problem(p)
    assert not report.ok
    assert any(i.code == "PRIOR_UNKNOWN_EMPLOYEE" for i in report.issues)


def test_prior_assignment_unknown_shift_is_error():
    p = _prior_problem([{"employee_id": "E1", "date": "2026-12-06", "shift_id": "ghost"}])
    report = validate_problem(p)
    assert not report.ok
    assert any(i.code == "PRIOR_UNKNOWN_SHIFT" for i in report.issues)


@pytest.mark.parametrize("day", ["2026-12-07", "2026-12-09"])
def test_prior_assignment_must_be_before_horizon(day):
    p = _prior_problem([{"employee_id": "E1", "date": day, "shift_id": "day"}])
    report = validate_problem(p)
    assert not report.ok
    assert any(i.code == "PRIOR_DATE_IN_HORIZON" for i in report.issues)


def test_valid_prior_assignment_has_no_prior_issues():
    p = _prior_problem([{"employee_id": "E1", "date": "2026-12-06", "shift_id": "day"}])
    report = validate_problem(p)
    assert report.ok
    assert not any(i.code.startswith("PRIOR_") for i in report.issues)


def test_coverage_params_accept_min_by_shift():
    c = Constraint(type="coverage", level="hard", params={"min_by_shift": {"morning": 4}})
    assert c.params["min_by_shift"] == {"morning": 4}


def test_coverage_params_reject_negative_headcount():
    with pytest.raises(PydanticValidationError):
        Constraint(type="coverage", level="hard", params={"min_by_shift": {"morning": -1}})


def test_demand_by_weekday_overrides_default():
    p = load_template("call_center")
    shift = p.shifts[0].model_copy(update={"demand": 3, "demand_by_weekday": {0: 5}})
    monday = date(2026, 12, 7)  # 周一
    tuesday = date(2026, 12, 8)
    assert p.demand_for(shift, monday) == 5
    assert p.demand_for(shift, tuesday) == 3


def test_unknown_constraint_type_rejected():
    with pytest.raises(PydanticValidationError):
        ScheduleProblem(
            template="call_center",
            horizon={"start": "2026-12-01", "days": 7},
            shifts=[{"id": "day", "start": "08:00", "end": "16:00"}],
            employees=[{"id": "E1", "skills": ["L1"]}],
            constraints=[{"type": "no_such_rule", "level": "hard"}],
        )


def test_duplicate_shift_ids_rejected():
    with pytest.raises(PydanticValidationError):
        ScheduleProblem(
            template="call_center",
            horizon={"start": "2026-12-01", "days": 7},
            shifts=[
                {"id": "day", "start": "08:00", "end": "16:00"},
                {"id": "day", "start": "16:00", "end": "00:00"},
            ],
            employees=[{"id": "E1", "skills": ["L1"]}],
            constraints=[{"type": "coverage", "level": "hard"}],
        )


def test_out_of_range_or_malformed_times_rejected():
    for start in ("25:00", "-1:00", "08:75"):
        with pytest.raises(PydanticValidationError):
            Shift(id="x", start=start, end="08:00")
    with pytest.raises(PydanticValidationError):
        Shift(id="x", start="08:00", end="08:00")


def test_unknown_fields_rejected():
    with pytest.raises(PydanticValidationError):
        Employee(id="E1", skills=[], unavail_dates=[])
    with pytest.raises(PydanticValidationError):
        ScheduleProblem(
            template="call_center",
            horizon={"start": "2026-12-01", "days": 7},
            shifts=[{"id": "day", "start": "08:00", "end": "16:00"}],
            employees=[{"id": "E1", "skills": ["L1"]}],
            constraints=[{"type": "coverage", "level": "hard"}],
            solver="ortools",
        )


def test_negative_weight_rejected():
    with pytest.raises(PydanticValidationError):
        Constraint(type="fairness", level="soft", weight=-1)


def test_template_cache_not_polluted():
    p = load_template("call_center")
    p.shifts[0].demand = 99
    assert load_template("call_center").shifts[0].demand != 99
