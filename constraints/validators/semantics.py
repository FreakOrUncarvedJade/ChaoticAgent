from collections import Counter

from constraints.dsl.models import (
    DemandInterval,
    ScheduleProblem,
    covering_shifts,
    demand_intervals_for,
    interval_window,
    shift_hours,
)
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


def _interval_demand_enabled(problem: ScheduleProblem) -> bool:
    return any(
        c.type == "coverage" and c.level == "hard" and c.params.get("source") == "interval_demand"
        for c in problem.constraints
    )


def _interval_hours(interval: DemandInterval) -> float:
    start, end = interval_window(interval)
    return interval.agents_required * (end - start) / 60


def _demand_hours(problem: ScheduleProblem) -> tuple[float, float]:
    """返回 (总需求人时, 时间片需求人时)；时间片未启用时第二项为 0。"""
    if _interval_demand_enabled(problem):
        interval_hours = sum(
            _interval_hours(interval)
            for day in problem.dates()
            for interval in demand_intervals_for(problem, day)
        )
        return interval_hours, interval_hours
    total = sum(
        problem.demand_for(shift, day) * shift_hours(shift)
        for shift in problem.shifts
        for day in problem.dates()
    )
    return total, 0.0


def _capacity(problem: ScheduleProblem) -> list[Issue]:
    issues: list[Issue] = []
    total_capacity_hours = sum(e.max_weekly_hours for e in problem.employees)
    total_demand_hours, _ = _demand_hours(problem)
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


def _interval_coverage(problem: ScheduleProblem) -> list[Issue]:
    issues: list[Issue] = []
    has_interval_coverage = False
    reported: set[tuple] = set()
    for idx, c in enumerate(problem.constraints):
        if c.type != "coverage" or c.params.get("source") != "interval_demand":
            continue
        has_interval_coverage = True
        if c.params.get("min_by_shift"):
            issues.append(
                Issue(
                    code="COVERAGE_MIN_WITH_INTERVAL",
                    severity="error",
                    message="coverage 声明 source=interval_demand 时不能同时使用 min_by_shift",
                    constraint_index=idx,
                )
            )
        if not problem.demand_intervals:
            issues.append(
                Issue(
                    code="MISSING_DEMAND_INTERVALS",
                    severity="error",
                    message="coverage 声明 source=interval_demand，但 problem.demand_intervals 为空",
                    constraint_index=idx,
                )
            )
            continue
        for day in problem.dates():
            for interval in demand_intervals_for(problem, day):
                if interval.agents_required <= 0 or covering_shifts(problem, day, interval):
                    continue
                key = (
                    interval.weekday,
                    interval.date,
                    interval.start,
                    interval.end,
                    interval.agents_required,
                )
                if key in reported:
                    continue
                reported.add(key)
                scope = f"date={interval.date}" if interval.date else f"weekday={interval.weekday}"
                issues.append(
                    Issue(
                        code="INTERVAL_NOT_COVERABLE",
                        severity="error",
                        message=(f"需求区间 {scope} {interval.start}-{interval.end} 没有任何班次能完整覆盖"),
                        constraint_index=idx,
                    )
                )
    if problem.demand_intervals and not has_interval_coverage:
        issues.append(
            Issue(
                code="DEMAND_INTERVALS_UNUSED",
                severity="warning",
                message="已提供 demand_intervals，但没有任何 coverage 约束使用 source=interval_demand",
            )
        )
    return issues


def _succession_refs(problem: ScheduleProblem) -> list[Issue]:
    shift_ids = {s.id for s in problem.shifts}
    issues: list[Issue] = []
    for idx, c in enumerate(problem.constraints):
        if c.type != "forbidden_successions":
            continue
        unknown = sorted({sid for pair in c.params.get("pairs") or [] for sid in pair} - shift_ids)
        if unknown:
            issues.append(
                Issue(
                    code="SUCCESSION_UNKNOWN_SHIFT",
                    severity="error",
                    message=f"班次继任约束引用了不存在的班次：{', '.join(unknown)}",
                    constraint_index=idx,
                )
            )
    return issues


def _interval_skills(problem: ScheduleProblem) -> list[Issue]:
    """需求区间声明的技能必须至少有一名员工具备，否则该需求永远无法满足。"""
    issues: list[Issue] = []
    known = {skill for emp in problem.employees for skill in emp.skills}
    reported: set[str] = set()
    for interval in problem.demand_intervals:
        if interval.skill is None or interval.skill in known or interval.skill in reported:
            continue
        reported.add(interval.skill)
        issues.append(
            Issue(
                code="DEMAND_SKILL_UNKNOWN",
                severity="error",
                message=f"需求区间引用了不存在的技能：{interval.skill}（没有任何员工拥有该技能）",
            )
        )
    return issues


def _fairness_history_refs(problem: ScheduleProblem) -> list[Issue]:
    issues: list[Issue] = []
    employee_ids = {e.id for e in problem.employees}
    for idx, c in enumerate(problem.constraints):
        if c.type != "fairness":
            continue
        unknown = sorted(set(c.params.get("history") or {}) - employee_ids)
        if unknown:
            issues.append(
                Issue(
                    code="FAIRNESS_HISTORY_UNKNOWN_EMPLOYEE",
                    severity="warning",
                    message=f"公平历史里的员工不在当前排班中：{', '.join(unknown)}",
                    constraint_index=idx,
                )
            )
    return issues


def _prior_assignments(problem: ScheduleProblem) -> list[Issue]:
    issues: list[Issue] = []
    employee_ids = {e.id for e in problem.employees}
    shift_ids = {s.id for s in problem.shifts}
    for idx, a in enumerate(problem.prior_assignments):
        if a.employee_id not in employee_ids:
            issues.append(
                Issue(
                    code="PRIOR_UNKNOWN_EMPLOYEE",
                    severity="error",
                    message=f"历史排班引用了不存在的员工：{a.employee_id}",
                    path=f"prior_assignments[{idx}].employee_id",
                )
            )
        if a.shift_id not in shift_ids:
            issues.append(
                Issue(
                    code="PRIOR_UNKNOWN_SHIFT",
                    severity="error",
                    message=f"历史排班引用了不存在的班次：{a.shift_id}",
                    path=f"prior_assignments[{idx}].shift_id",
                )
            )
        if a.date >= problem.horizon.start:
            issues.append(
                Issue(
                    code="PRIOR_DATE_IN_HORIZON",
                    severity="error",
                    message=(f"历史排班日期 {a.date} 必须早于 horizon 开始日 {problem.horizon.start}"),
                    path=f"prior_assignments[{idx}].date",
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
        + _interval_coverage(problem)
        + _interval_skills(problem)
        + _succession_refs(problem)
        + _fairness_history_refs(problem)
        + _prior_assignments(problem)
    )
    total_demand_hours, interval_demand_hours = _demand_hours(problem)
    stats = {
        "employees": len(problem.employees),
        "shifts": len(problem.shifts),
        "days": problem.horizon.days,
        "demand_intervals": len(problem.demand_intervals),
        "interval_demand_hours": round(interval_demand_hours, 2),
        "total_demand_hours": round(total_demand_hours, 2),
        "total_capacity_hours": round(sum(e.max_weekly_hours for e in problem.employees), 2),
        "hard_constraints": sum(1 for c in problem.constraints if c.level == "hard"),
        "soft_constraints": sum(1 for c in problem.constraints if c.level == "soft"),
        "shift_mix": dict(Counter(s.id for s in problem.shifts)),
    }
    return ValidationReport(ok=not any(i.severity == "error" for i in issues), issues=issues, stats=stats)
