from datetime import date

import pytest
from pydantic import ValidationError as PydanticValidationError

from constraints.dsl.models import (
    Constraint,
    DemandInterval,
    ScheduleProblem,
    Shift,
    covering_shifts,
    demand_intervals_for,
    interval_window,
    shift_window,
)
from constraints.dsl.templates import load_template
from constraints.validators.semantics import validate_problem


def _problem(*, shifts, employees=None, constraints=None, intervals=None, days=1, start="2026-12-07"):
    return ScheduleProblem.model_validate(
        {
            "template": "call_center",
            "horizon": {"start": start, "days": days},
            "shifts": shifts,
            "employees": employees or [{"id": "E1", "skills": ["L1"]}],
            "constraints": (
                constraints if constraints is not None else [{"type": "coverage", "level": "hard"}]
            ),
            "demand_intervals": intervals or [],
        }
    )


@pytest.mark.parametrize("bad", ["08:15", "08:29", "08:31", "08:59"])
def test_shift_start_must_align_to_30_minute_grid(bad):
    with pytest.raises(PydanticValidationError) as excinfo:
        Shift(id="x", start=bad, end="16:00")
    assert "30 分钟" in str(excinfo.value)


def test_shift_end_must_align_to_30_minute_grid():
    with pytest.raises(PydanticValidationError) as excinfo:
        Shift(id="x", start="08:00", end="16:15")
    assert "30 分钟" in str(excinfo.value)


@pytest.mark.parametrize(("start", "end"), [("08:15", "10:00"), ("08:00", "10:15")])
def test_demand_interval_times_must_align_to_30_minute_grid(start, end):
    with pytest.raises(PydanticValidationError) as excinfo:
        DemandInterval(weekday=0, start=start, end=end, agents_required=1)
    assert "30 分钟" in str(excinfo.value)


@pytest.mark.parametrize(("start", "end"), [("10:00", "09:00"), ("10:00", "10:00")])
def test_demand_interval_start_must_be_before_end(start, end):
    with pytest.raises(PydanticValidationError):
        DemandInterval(weekday=0, start=start, end=end, agents_required=1)


def test_demand_interval_rejects_weekday_and_date_together():
    with pytest.raises(PydanticValidationError):
        DemandInterval(weekday=0, date=date(2026, 12, 7), start="08:00", end="10:00", agents_required=1)


def test_demand_interval_requires_weekday_or_date():
    with pytest.raises(PydanticValidationError) as excinfo:
        DemandInterval(start="08:00", end="10:00", agents_required=1)
    assert "weekday 或 date" in str(excinfo.value)


def test_demand_interval_max_agents_defaults_to_none():
    interval = DemandInterval(weekday=0, start="08:00", end="10:00", agents_required=2)
    assert interval.max_agents is None


def test_demand_interval_accepts_max_agents_at_or_above_required():
    interval = DemandInterval(weekday=0, start="08:00", end="10:00", agents_required=2, max_agents=3)
    assert interval.max_agents == 3
    exact = DemandInterval(weekday=0, start="08:00", end="10:00", agents_required=2, max_agents=2)
    assert exact.max_agents == 2


def test_demand_interval_rejects_max_agents_below_required():
    with pytest.raises(PydanticValidationError) as excinfo:
        DemandInterval(weekday=0, start="08:00", end="10:00", agents_required=3, max_agents=2)
    assert "max_agents" in str(excinfo.value)


def test_demand_interval_arrivals_is_optional_provenance():
    interval = DemandInterval(weekday=0, start="08:00", end="08:30", agents_required=2, arrivals=26)
    assert interval.arrivals == 26
    assert interval.agents_required == 2
    assert DemandInterval(weekday=0, start="08:00", end="08:30", agents_required=2).arrivals is None


def test_demand_interval_rejects_negative_arrivals():
    with pytest.raises(PydanticValidationError):
        DemandInterval(weekday=0, start="08:00", end="08:30", agents_required=1, arrivals=-1)


def test_interval_window_treats_00_00_end_as_1440():
    morning = DemandInterval(date=date(2026, 12, 7), start="08:00", end="08:30", agents_required=1)
    assert interval_window(morning) == (480, 510)
    late = DemandInterval(date=date(2026, 12, 7), start="23:30", end="00:00", agents_required=1)
    assert interval_window(late) == (1410, 1440)


def test_shift_window_rolls_over_midnight():
    evening = Shift(id="evening", start="16:00", end="00:00")
    assert shift_window(evening) == (960, 1440)
    night = Shift(id="night", start="22:00", end="06:00")
    assert shift_window(night) == (1320, 1800)


def test_demand_intervals_for_matches_weekday():
    monday = DemandInterval(weekday=0, start="08:00", end="10:00", agents_required=2)
    tuesday = DemandInterval(weekday=1, start="09:00", end="11:00", agents_required=1)
    p = _problem(
        shifts=[{"id": "day", "start": "08:00", "end": "16:00"}], intervals=[monday, tuesday], days=2
    )
    assert demand_intervals_for(p, date(2026, 12, 7)) == [monday]
    assert demand_intervals_for(p, date(2026, 12, 8)) == [tuesday]


def test_demand_intervals_for_date_overrides_weekday():
    weekday_rule = DemandInterval(weekday=0, start="08:00", end="10:00", agents_required=2)
    date_override = DemandInterval(date=date(2026, 12, 7), start="07:00", end="08:00", agents_required=3)
    p = _problem(
        shifts=[{"id": "day", "start": "08:00", "end": "16:00"}],
        intervals=[weekday_rule, date_override],
        days=1,
    )
    assert demand_intervals_for(p, date(2026, 12, 7)) == [date_override]


def test_covering_shifts_uses_full_containment():
    p = _problem(
        shifts=[
            {"id": "early", "start": "08:00", "end": "16:00"},
            {"id": "mid", "start": "09:00", "end": "17:00"},
        ],
        days=1,
    )
    interval = DemandInterval(date=date(2026, 12, 7), start="08:00", end="08:30", agents_required=1)
    assert covering_shifts(p, date(2026, 12, 7), interval) == [(p.shift_by_id("early"), date(2026, 12, 7))]


def test_covering_shifts_excludes_shift_starting_after_interval():
    p = _problem(shifts=[{"id": "mid", "start": "09:00", "end": "17:00"}], days=1)
    interval = DemandInterval(date=date(2026, 12, 7), start="08:00", end="08:30", agents_required=1)
    assert covering_shifts(p, date(2026, 12, 7), interval) == []


def test_covering_shifts_includes_previous_day_overnight_shift():
    p = _problem(shifts=[{"id": "night", "start": "22:00", "end": "06:00"}], days=2)
    interval = DemandInterval(date=date(2026, 12, 8), start="00:00", end="00:30", agents_required=1)
    assert covering_shifts(p, date(2026, 12, 8), interval) == [(p.shift_by_id("night"), date(2026, 12, 7))]


def test_covering_shifts_ignores_previous_day_outside_horizon():
    p = _problem(shifts=[{"id": "night", "start": "22:00", "end": "06:00"}], days=1, start="2026-12-08")
    interval = DemandInterval(date=date(2026, 12, 8), start="00:00", end="00:30", agents_required=1)
    assert covering_shifts(p, date(2026, 12, 8), interval) == []


def test_covering_shifts_covers_interval_ending_at_midnight():
    p = _problem(shifts=[{"id": "evening", "start": "16:00", "end": "00:00"}], days=1)
    interval = DemandInterval(date=date(2026, 12, 7), start="23:30", end="00:00", agents_required=1)
    assert covering_shifts(p, date(2026, 12, 7), interval) == [(p.shift_by_id("evening"), date(2026, 12, 7))]


def test_covering_shifts_filters_by_interval_skill():
    p = _problem(
        shifts=[
            {"id": "early-nurse", "start": "07:00", "end": "15:00", "required_skills": ["nurse"]},
            {"id": "early-doctor", "start": "07:00", "end": "15:00", "required_skills": ["doctor"]},
            {"id": "early-plain", "start": "07:00", "end": "15:00"},
        ],
        days=1,
    )
    day = date(2026, 12, 7)
    nurse = DemandInterval(date=day, start="07:00", end="07:30", agents_required=1, skill="nurse")
    assert covering_shifts(p, day, nurse) == [(p.shift_by_id("early-nurse"), day)]
    untyped = DemandInterval(date=day, start="07:00", end="07:30", agents_required=1)
    assert {s.id for s, _d in covering_shifts(p, day, untyped)} == {
        "early-nurse",
        "early-doctor",
        "early-plain",
    }


def test_interval_skill_unknown_is_error():
    p = _problem(
        shifts=[{"id": "early-nurse", "start": "07:00", "end": "15:00", "required_skills": ["nurse"]}],
        employees=[{"id": "E1", "skills": ["nurse"]}],
        intervals=[
            {
                "date": "2026-12-07",
                "start": "07:00",
                "end": "08:00",
                "agents_required": 1,
                "skill": "doctor",
            }
        ],
        constraints=[{"type": "coverage", "level": "hard", "params": {"source": "interval_demand"}}],
    )
    report = validate_problem(p)
    errors = [i for i in report.issues if i.code == "DEMAND_SKILL_UNKNOWN"]
    assert errors and "doctor" in errors[0].message


def test_coverage_source_defaults_to_shift_demand():
    c = Constraint(type="coverage", level="hard")
    assert c.params["source"] == "shift_demand"


def test_coverage_min_by_shift_with_interval_demand_is_error():
    p = _problem(
        shifts=[{"id": "day", "start": "08:00", "end": "16:00"}],
        intervals=[{"date": "2026-12-07", "start": "08:00", "end": "10:00", "agents_required": 1}],
        constraints=[
            {
                "type": "coverage",
                "level": "hard",
                "params": {"source": "interval_demand", "min_by_shift": {"day": 1}},
            }
        ],
    )
    report = validate_problem(p)
    errors = [i for i in report.issues if i.code == "COVERAGE_MIN_WITH_INTERVAL"]
    assert errors and errors[0].constraint_index == 0


def test_interval_demand_without_intervals_is_error():
    p = _problem(
        shifts=[{"id": "day", "start": "08:00", "end": "16:00"}],
        constraints=[{"type": "coverage", "level": "hard", "params": {"source": "interval_demand"}}],
    )
    report = validate_problem(p)
    assert any(i.code == "MISSING_DEMAND_INTERVALS" for i in report.issues)


def test_interval_not_coverable_by_any_shift_is_error():
    p = _problem(
        shifts=[{"id": "late", "start": "09:00", "end": "17:00"}],
        intervals=[{"date": "2026-12-07", "start": "08:00", "end": "10:00", "agents_required": 1}],
        constraints=[{"type": "coverage", "level": "hard", "params": {"source": "interval_demand"}}],
    )
    report = validate_problem(p)
    errors = [i for i in report.issues if i.code == "INTERVAL_NOT_COVERABLE"]
    assert errors and "08:00-10:00" in errors[0].message


def test_demand_intervals_without_interval_coverage_is_warning():
    base = load_template("call_center")
    p = base.model_copy(
        update={
            "demand_intervals": [DemandInterval(weekday=0, start="08:00", end="10:00", agents_required=2)]
        }
    )
    report = validate_problem(p)
    assert report.ok
    assert any(i.code == "DEMAND_INTERVALS_UNUSED" and i.severity == "warning" for i in report.issues)


def test_interval_demand_stats_use_interval_hours():
    p = _problem(
        shifts=[{"id": "day", "start": "08:00", "end": "16:00"}],
        employees=[{"id": "E1", "skills": ["L1"], "max_weekly_hours": 40}],
        intervals=[{"date": "2026-12-07", "start": "08:00", "end": "10:00", "agents_required": 2}],
        constraints=[{"type": "coverage", "level": "hard", "params": {"source": "interval_demand"}}],
    )
    report = validate_problem(p)
    assert report.stats["demand_intervals"] == 1
    assert report.stats["interval_demand_hours"] == 4.0
    assert report.stats["total_demand_hours"] == 4.0
