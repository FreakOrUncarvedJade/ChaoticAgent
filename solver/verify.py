from collections import Counter
from datetime import date, timedelta
from itertools import pairwise

from constraints.dsl.models import (
    ConstraintViolation,
    ScheduleProblem,
    covering_shifts,
    demand_intervals_for,
    parse_hhmm,
    shift_hours,
)
from solver.model import Assignment, attribute_mismatch


def _ci(problem: ScheduleProblem, kind: str) -> int:
    """索引为 0 时也必须返回 0，不能用 `or -1` 兜底。"""
    for idx, c in enumerate(problem.constraints):
        if c.type == kind:
            return idx
    return -1


def verify_solution(problem: ScheduleProblem, assignments: list[Assignment]) -> list[ConstraintViolation]:
    """独立复核排班：按求解器的硬约束口径逐项重算，不复用求解器内部状态。"""
    violations: list[ConstraintViolation] = []
    employees = {e.id: e for e in problem.employees}
    shifts = {s.id: s for s in problem.shifts}
    dates = set(problem.dates())

    hard_day_off_days = [
        set(c.params.get("days", []))
        for c in problem.constraints
        if c.type == "required_day_off" and c.level == "hard"
    ]
    hard_day_off_days = [days for days in hard_day_off_days if days]
    hard_attribute = any(
        c.type == "attribute_match" and c.level == "hard" for c in problem.constraints
    )

    for a in assignments:
        if a.employee_id not in employees or a.shift_id not in shifts:
            violations.append(
                ConstraintViolation(
                    constraint_index=-1,
                    constraint_type="reference",
                    message=f"排班引用了不存在的员工或班次: {a.employee_id}/{a.shift_id}",
                )
            )
            continue
        emp, shift = employees[a.employee_id], shifts[a.shift_id]
        if a.date not in dates:
            violations.append(
                ConstraintViolation(
                    constraint_index=-1,
                    constraint_type="reference",
                    message=f"{emp.id} 在 horizon 外的 {a.date} 被排班",
                    details={"employee_id": emp.id, "date": a.date.isoformat()},
                )
            )
            continue
        if a.date in set(emp.unavailable):
            violations.append(
                ConstraintViolation(
                    constraint_index=-1,
                    constraint_type="unavailable",
                    message=f"{emp.id} 在 {a.date} 不可用却被排班",
                    details={"employee_id": emp.id, "date": a.date.isoformat()},
                )
            )
        if shift.required_skills and not set(shift.required_skills).issubset(set(emp.skills)):
            violations.append(
                ConstraintViolation(
                    constraint_index=_ci(problem, "skill_match"),
                    constraint_type="skill_match",
                    message=f"{emp.id} 缺少班次 {shift.id} 要求的资质 {shift.required_skills}",
                    details={"employee_id": emp.id, "shift_id": shift.id},
                )
            )
        if hard_attribute and attribute_mismatch(emp, shift):
            violations.append(
                ConstraintViolation(
                    constraint_index=_ci(problem, "attribute_match"),
                    constraint_type="attribute_match",
                    message=f"{emp.id} 不满足班次 {shift.id} 的自定义维度要求 {shift.requirements}",
                    details={
                        "employee_id": emp.id,
                        "shift_id": shift.id,
                        "requirements": shift.requirements,
                        "attributes": emp.attributes,
                    },
                )
            )
        for days in hard_day_off_days:
            if a.date.weekday() in days:
                violations.append(
                    ConstraintViolation(
                        constraint_index=_ci(problem, "required_day_off"),
                        constraint_type="required_day_off",
                        message=f"{emp.id} 在 {a.date}（星期 {a.date.weekday()}）应休息却被排班",
                        details={
                            "employee_id": emp.id,
                            "date": a.date.isoformat(),
                            "weekday": a.date.weekday(),
                        },
                    )
                )
                break

    per_emp_day = Counter((a.employee_id, a.date) for a in assignments)
    for (eid, day), count in per_emp_day.items():
        if count > 1:
            violations.append(
                ConstraintViolation(
                    constraint_index=_ci(problem, "max_one_shift_per_day"),
                    constraint_type="max_one_shift_per_day",
                    message=f"{eid} 在 {day} 被排了 {count} 个班次",
                    details={"employee_id": eid, "date": day.isoformat(), "count": count},
                )
            )

    hard_coverage = [
        c
        for c in problem.constraints
        if c.type == "coverage"
        and c.level == "hard"
        and c.params.get("source", "shift_demand") == "shift_demand"
    ]
    if hard_coverage:
        minimums: dict[str, int] = {}
        for c in hard_coverage:
            for shift_id, count in (c.params.get("min_by_shift") or {}).items():
                minimums[shift_id] = max(minimums.get(shift_id, 0), int(count))
        for day in problem.dates():
            for shift in problem.shifts:
                demand = problem.effective_demand(shift, day, minimums)
                if demand <= 0:
                    continue
                assigned = sum(
                    1
                    for a in assignments
                    if a.date == day and a.shift_id == shift.id and a.employee_id in employees
                )
                if assigned < demand:
                    violations.append(
                        ConstraintViolation(
                            constraint_index=_ci(problem, "coverage"),
                            constraint_type="coverage",
                            message=f"{day} {shift.id} 覆盖不足：缺 {demand - assigned} 人",
                            details={
                                "date": day.isoformat(),
                                "shift_id": shift.id,
                                "demand": demand,
                                "assigned": assigned,
                            },
                        )
                    )

    for idx, c in enumerate(problem.constraints):
        if c.type != "coverage" or c.level != "hard" or c.params.get("source") != "interval_demand":
            continue
        reported_caps: set[tuple] = set()
        for day in problem.dates():
            for interval in demand_intervals_for(problem, day):
                if interval.agents_required <= 0:
                    continue
                covering = {
                    (assigned_day, shift.id)
                    for shift, assigned_day in covering_shifts(problem, day, interval)
                }
                assigned = sum(
                    1 for a in assignments if (a.date, a.shift_id) in covering and a.employee_id in employees
                )
                if assigned < interval.agents_required:
                    violations.append(
                        ConstraintViolation(
                            constraint_index=idx,
                            constraint_type="coverage",
                            message=(
                                f"{day} {interval.start}-{interval.end} "
                                f"覆盖不足：缺 {interval.agents_required - assigned} 人"
                            ),
                            details={
                                "date": day.isoformat(),
                                "interval_start": interval.start,
                                "interval_end": interval.end,
                                "agents_required": interval.agents_required,
                                "assigned": assigned,
                            },
                        )
                    )
                if interval.max_agents is None or assigned <= interval.max_agents:
                    continue
                cap_key = (day, frozenset(covering), interval.max_agents)
                if cap_key in reported_caps:
                    continue
                reported_caps.add(cap_key)
                violations.append(
                    ConstraintViolation(
                        constraint_index=idx,
                        constraint_type="coverage",
                        message=(
                            f"{day} {interval.start}-{interval.end} "
                            f"人数超出上限：已排 {assigned} 人，上限 {interval.max_agents} 人"
                        ),
                        details={
                            "date": day.isoformat(),
                            "interval_start": interval.start,
                            "interval_end": interval.end,
                            "max_agents": interval.max_agents,
                            "assigned": assigned,
                        },
                    )
                )

    minutes_by_emp: dict[str, list[tuple[date, int, int]]] = {}
    for a in assignments:
        if a.employee_id not in employees or a.shift_id not in shifts:
            continue
        shift = shifts[a.shift_id]
        start = parse_hhmm(shift.start)
        end = parse_hhmm(shift.end)
        if end <= start:
            end += 24 * 60
        minutes_by_emp.setdefault(a.employee_id, []).append((a.date, start, end))

    prior_by_emp: dict[str, list[tuple[date, int, int]]] = {}
    for a in problem.prior_assignments:
        shift = shifts.get(a.shift_id)
        if shift is None:
            continue
        start = parse_hhmm(shift.start)
        end = parse_hhmm(shift.end)
        if end <= start:
            end += 24 * 60
        prior_by_emp.setdefault(a.employee_id, []).append((a.date, start, end))

    hard_max_hours = [
        float(c.params["hours"])
        for c in problem.constraints
        if c.type == "max_weekly_hours" and c.level == "hard"
    ]
    hard_min_hours = [
        float(c.params["hours"])
        for c in problem.constraints
        if c.type == "min_weekly_hours" and c.level == "hard"
    ]
    required_min_hours = max(hard_min_hours) if hard_min_hours else None

    for emp in problem.employees:
        work = minutes_by_emp.get(emp.id, [])
        total = sum((end - start) / 60 for _day, start, end in work)
        limit = min([emp.max_weekly_hours, *hard_max_hours])
        if total > limit + 1e-6:
            violations.append(
                ConstraintViolation(
                    constraint_index=_ci(problem, "max_weekly_hours"),
                    constraint_type="max_weekly_hours",
                    message=f"{emp.id} 周工时 {total:.1f}h 超过上限 {limit}h",
                    details={"employee_id": emp.id, "hours": total, "limit": limit},
                )
            )
        if required_min_hours is not None and total < required_min_hours - 1e-6:
            violations.append(
                ConstraintViolation(
                    constraint_index=_ci(problem, "min_weekly_hours"),
                    constraint_type="min_weekly_hours",
                    message=f"{emp.id} 周工时 {total:.1f}h 低于下限 {required_min_hours}h",
                    details={"employee_id": emp.id, "hours": total, "limit": required_min_hours},
                )
            )

    hard_cost_budgets = [
        float(c.params["max_cost"])
        for c in problem.constraints
        if c.type == "cost_budget" and c.level == "hard"
    ]
    if hard_cost_budgets:
        budget = min(hard_cost_budgets)
        total_cost = sum(
            employees[a.employee_id].hourly_cost * shift_hours(shifts[a.shift_id])
            for a in assignments
            if a.employee_id in employees and a.shift_id in shifts
        )
        if total_cost > budget + 1e-6:
            violations.append(
                ConstraintViolation(
                    constraint_index=_ci(problem, "cost_budget"),
                    constraint_type="cost_budget",
                    message=f"人力成本 {total_cost:.2f} 元超过预算 {budget:.2f} 元",
                    details={"cost": total_cost, "limit": budget},
                )
            )

    rest_constraints = [
        c for c in problem.constraints if c.type == "rest_between_shifts" and c.level == "hard"
    ]
    for eid, work in minutes_by_emp.items():
        # 历史排班参与比较；只需复核“当前周期内的排班”这一侧是否满足休息间隔
        work_sorted = sorted(work + prior_by_emp.get(eid, []))
        for c in rest_constraints:
            need = float(c.params["min_hours"]) * 60
            for (d1, _s1, end1), (d2, s2, _e2) in pairwise(work_sorted):
                if d2 not in dates:
                    continue
                gap = (d2 - d1).days * 24 * 60 + s2 - end1
                if gap < need - 1e-9:
                    violations.append(
                        ConstraintViolation(
                            constraint_index=_ci(problem, "rest_between_shifts"),
                            constraint_type="rest_between_shifts",
                            message=f"{eid} 在 {d2} 前只休息了 {gap / 60:.1f}h，低于 {need / 60:.0f}h",
                            details={"employee_id": eid, "date": d2.isoformat(), "gap_hours": gap / 60},
                        )
                    )

    consecutive_constraints = [
        c for c in problem.constraints if c.type == "max_consecutive_days" and c.level == "hard"
    ]
    if consecutive_constraints:
        days_per_emp = {eid: {d for d, _s, _e in work} for eid, work in minutes_by_emp.items()}
        for c in consecutive_constraints:
            max_days = int(c.params["max_days"])
            for eid, worked_days in days_per_emp.items():
                prior_days = {d for d, _s, _e in prior_by_emp.get(eid, [])}
                boundary_run = 0
                cursor = problem.horizon.start - timedelta(days=1)
                while cursor in prior_days:
                    boundary_run += 1
                    cursor -= timedelta(days=1)
                longest = run = boundary_run
                for day in problem.dates():
                    run = run + 1 if day in worked_days else 0
                    longest = max(longest, run)
                if longest > max_days:
                    violations.append(
                        ConstraintViolation(
                            constraint_index=_ci(problem, "max_consecutive_days"),
                            constraint_type="max_consecutive_days",
                            message=f"{eid} 连续工作 {longest} 天，超过上限 {max_days} 天",
                            details={"employee_id": eid, "consecutive_days": longest, "limit": max_days},
                        )
                    )
    succession_constraints = [
        c for c in problem.constraints if c.type == "forbidden_successions" and c.level == "hard"
    ]
    if succession_constraints:
        previous_by_day = {(a.employee_id, a.date + timedelta(days=1)): a.shift_id for a in assignments}
        last_prior: dict[str, dict] = {}
        for prior in problem.prior_assignments:
            current = last_prior.get(prior.employee_id)
            if current is None or prior.date > current.date:
                last_prior[prior.employee_id] = prior
        for c in succession_constraints:
            pairs = {(prev, nxt) for prev, nxt in (c.params.get("pairs") or [])}
            for a in assignments:
                prev_shift = previous_by_day.get((a.employee_id, a.date))
                if prev_shift is None and a.date == problem.horizon.start:
                    prior = last_prior.get(a.employee_id)
                    if prior is not None and prior.date == a.date - timedelta(days=1):
                        prev_shift = prior.shift_id
                if prev_shift is not None and (prev_shift, a.shift_id) in pairs:
                    violations.append(
                        ConstraintViolation(
                            constraint_index=_ci(problem, "forbidden_successions"),
                            constraint_type="forbidden_successions",
                            message=(
                                f"{a.employee_id} 在 {a.date} 的 {a.shift_id} "
                                f"紧接前一天的 {prev_shift}，属于禁止的班次继任"
                            ),
                            details={
                                "employee_id": a.employee_id,
                                "date": a.date.isoformat(),
                                "shift_id": a.shift_id,
                                "previous_shift_id": prev_shift,
                            },
                        )
                    )
    return violations
