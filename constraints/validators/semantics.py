from collections import Counter

from constraints.dsl.models import ScheduleProblem, shift_hours
from constraints.validators import Issue, ValidationReport
from constraints.validators.syntax import validate_syntax


def _skill_gaps(problem: ScheduleProblem) -> list[Issue]:
    issues: list[Issue] = []
    for shift in problem.shifts:
        if not shift.required_skills:
            continue
        capable = sum(1 for e in problem.employees if set(shift.required_skills).issubset(set(e.skills)))
        needed = max(problem.demand_for(shift, day) for day in problem.dates())
        if capable < needed:
            issues.append(
                Issue(
                    code="SKILL_UNCOVERED",
                    severity="error",
                    message=f"班次 {shift.id} 需要 {shift.required_skills}，仅 {capable} 人符合（需求 {needed} 人）",
                    path=f"shifts.{shift.id}.required_skills",
                )
            )
    return issues


def _capacity(problem: ScheduleProblem) -> list[Issue]:
    issues: list[Issue] = []
    total_capacity_hours = sum(e.max_weekly_hours for e in problem.employees)
    total_demand_hours = sum(
        problem.demand_for(shift, day) * shift_hours(shift)
        for shift in problem.shifts
        for day in problem.dates()
    )
    if total_demand_hours > total_capacity_hours:
        issues.append(
            Issue(
                code="DEMAND_EXCEEDS_CAPACITY",
                severity="error",
                message=(
                    f"总需求 {total_demand_hours:.0f} 人时，超过总可用工时 "
                    f"{total_capacity_hours:.0f} 人时，一定不可行"
                ),
            )
        )
    return issues


def _rest_gaps(problem: ScheduleProblem) -> list[Issue]:
    issues: list[Issue] = []
    for idx, c in enumerate(problem.constraints):
        if c.type != "rest_between_shifts":
            continue
        min_hours = float(c.params["min_hours"])
        if min_hours > 24:
            issues.append(
                Issue(
                    code="REST_LONGER_THAN_GAP",
                    severity="warning",
                    message=f"班间休息要求 {min_hours}h 超过 24h，任何连续两天排班都会冲突",
                    constraint_index=idx,
                )
            )
    return issues


def _unavailability(problem: ScheduleProblem) -> list[Issue]:
    issues: list[Issue] = []
    horizon_dates = set(problem.dates())
    for emp in problem.employees:
        unavailable_days = set(emp.unavailable) & horizon_dates
        if len(unavailable_days) >= problem.horizon.days:
            issues.append(
                Issue(
                    code="UNAVAILABLE_ALL_DAYS",
                    severity="error",
                    message=f"员工 {emp.id} 在整个周期都不可用",
                    path=f"employees.{emp.id}.unavailable",
                )
            )
    return issues


def _coverage_level(problem: ScheduleProblem) -> list[Issue]:
    issues: list[Issue] = []
    for idx, c in enumerate(problem.constraints):
        if c.type == "coverage" and c.level == "soft":
            issues.append(
                Issue(
                    code="SOFT_ONLY_COVERAGE",
                    severity="warning",
                    message="覆盖被设为软约束，排班可能缺岗",
                    constraint_index=idx,
                )
            )
    return issues


def _coverage_shift_refs(problem: ScheduleProblem) -> list[Issue]:
    shift_ids = {s.id for s in problem.shifts}
    issues: list[Issue] = []
    for idx, c in enumerate(problem.constraints):
        if c.type != "coverage":
            continue
        unknown = sorted(set(c.params.get("min_by_shift") or {}) - shift_ids)
        if unknown:
            issues.append(
                Issue(
                    code="UNKNOWN_COVERAGE_SHIFT",
                    severity="error",
                    message=f"覆盖约束引用了不存在的班次：{', '.join(unknown)}",
                    constraint_index=idx,
                )
            )
    return issues


def validate_problem(problem: ScheduleProblem) -> ValidationReport:
    syntax = validate_syntax(problem)
    if not syntax.ok:
        return syntax
    issues = (
        _capacity(problem)
        + _skill_gaps(problem)
        + _unavailability(problem)
        + _rest_gaps(problem)
        + _coverage_level(problem)
        + _coverage_shift_refs(problem)
    )
    total_demand_hours = sum(
        problem.demand_for(shift, day) * shift_hours(shift)
        for shift in problem.shifts
        for day in problem.dates()
    )
    stats = {
        "employees": len(problem.employees),
        "shifts": len(problem.shifts),
        "days": problem.horizon.days,
        "total_demand_hours": round(total_demand_hours, 2),
        "total_capacity_hours": round(sum(e.max_weekly_hours for e in problem.employees), 2),
        "hard_constraints": sum(1 for c in problem.constraints if c.level == "hard"),
        "soft_constraints": sum(1 for c in problem.constraints if c.level == "soft"),
        "shift_mix": dict(Counter(s.id for s in problem.shifts)),
    }
    return ValidationReport(ok=not any(i.severity == "error" for i in issues), issues=issues, stats=stats)
