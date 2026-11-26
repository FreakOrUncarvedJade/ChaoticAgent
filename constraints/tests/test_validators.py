from datetime import date, timedelta

from constraints.dsl.models import Constraint, Employee, Shift
from constraints.dsl.templates import load_template
from constraints.validators.semantics import validate_problem


def _problem(**overrides):
    base = load_template("call_center")
    return base.model_copy(update=overrides)


def test_healthy_template_passes():
    report = validate_problem(load_template("call_center"))
    assert report.ok, [i.message for i in report.issues]
    assert report.stats["total_demand_hours"] > 0


def test_demand_exceeds_capacity_is_error():
    shifts = [Shift(id="day", start="08:00", end="16:00", demand=50)]
    employees = [Employee(id=f"E{i}", skills=["L1"], max_weekly_hours=40) for i in range(2)]
    p = _problem(shifts=shifts, employees=employees, constraints=[Constraint(type="coverage", level="hard")])
    report = validate_problem(p)
    assert not report.ok
    assert any(i.code == "DEMAND_EXCEEDS_CAPACITY" for i in report.issues)


def test_coverage_min_by_shift_unknown_shift_is_error():
    p = _problem(
        constraints=[Constraint(type="coverage", level="hard", params={"min_by_shift": {"dawn": 2}})]
    )
    report = validate_problem(p)
    assert not report.ok
    assert any(i.code == "UNKNOWN_COVERAGE_SHIFT" for i in report.issues)


def test_forbidden_succession_unknown_shift_is_error():
    p = _problem(
        constraints=[
            Constraint(
                type="forbidden_successions",
                level="hard",
                params={"pairs": [["morning", "ghost"]]},
            )
        ]
    )
    report = validate_problem(p)
    assert not report.ok
    codes = [i.code for i in report.issues]
    assert "SUCCESSION_UNKNOWN_SHIFT" in codes


def test_skill_gap_detected():
    shifts = [Shift(id="icu", start="08:00", end="20:00", demand=1, required_skills=["ICU"])]
    employees = [Employee(id="E1", skills=["RN"], max_weekly_hours=40)]
    p = _problem(shifts=shifts, employees=employees, constraints=[Constraint(type="coverage")])
    report = validate_problem(p)
    assert any(i.code == "SKILL_UNCOVERED" for i in report.issues)


def test_employee_unavailable_every_day_is_error():
    days = 7
    emp = Employee(
        id="E1",
        skills=["L1"],
        max_weekly_hours=40,
        unavailable=[date(2026, 12, 7) + timedelta(days=i) for i in range(days)],
    )
    p = _problem(employees=[emp])
    report = validate_problem(p)
    assert any(i.code == "UNAVAILABLE_ALL_DAYS" for i in report.issues)


def test_coverage_declared_soft_is_warning_not_error():
    p = load_template("call_center").model_copy(deep=True)
    for c in p.constraints:
        if c.type == "coverage":
            c.level = "soft"
    report = validate_problem(p)
    assert report.ok
    assert any(i.code == "SOFT_ONLY_COVERAGE" and i.severity == "warning" for i in report.issues)


def test_unavailability_outside_horizon_not_counted():
    emp = Employee(
        id="E1",
        skills=["L1"],
        max_weekly_hours=40,
        unavailable=[date(2026, 1, 1) + timedelta(days=i) for i in range(7)],
    )
    p = _problem(employees=[emp])
    report = validate_problem(p)
    assert not any(i.code == "UNAVAILABLE_ALL_DAYS" for i in report.issues)


def test_skill_gap_uses_weekday_peak_demand():
    shifts = [
        Shift(
            id="peak",
            start="10:00",
            end="18:00",
            demand=0,
            required_skills=["ICU"],
            demand_by_weekday={0: 5},
        )
    ]
    employees = [Employee(id=f"E{i}", skills=["ICU"], max_weekly_hours=40) for i in range(2)]
    p = _problem(shifts=shifts, employees=employees)
    report = validate_problem(p)
    assert any(i.code == "SKILL_UNCOVERED" for i in report.issues)


def test_healthy_stats_match_expected():
    report = validate_problem(load_template("call_center"))
    assert report.stats["total_demand_hours"] == 368.0
    # 16 人（10 + 6）：10 人无法覆盖真实 Erlang C 曲线（峰值 4 人/30min），留出余量
    assert report.stats["total_capacity_hours"] == 616.0


def test_rest_exactly_24_hours_not_flagged():
    exactly_24 = _problem(constraints=[Constraint(type="rest_between_shifts", params={"min_hours": 24})])
    assert not any(i.code == "REST_LONGER_THAN_GAP" for i in validate_problem(exactly_24).issues)

    stricter = _problem(
        constraints=[
            Constraint(type="rest_between_shifts", params={"min_hours": 24}),
            Constraint(type="rest_between_shifts", params={"min_hours": 30}),
        ]
    )
    assert any(
        i.code == "REST_LONGER_THAN_GAP" and i.severity == "warning"
        for i in validate_problem(stricter).issues
    )
