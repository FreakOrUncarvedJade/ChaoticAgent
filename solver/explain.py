from collections import Counter

from pydantic import BaseModel, Field

from constraints.dsl.models import (
    ScheduleProblem,
    covering_shifts,
    demand_intervals_for,
    shift_hours,
)
from solver.model import Assignment, is_night_shift
from solver.solve import SolveResult


class Explanation(BaseModel):
    summary: str
    binding: list[str] = Field(default_factory=list)
    per_employee: dict[str, str] = Field(default_factory=dict)
    cost: dict = Field(default_factory=dict)
    fairness: dict = Field(default_factory=dict)
    violations: list[str] = Field(default_factory=list)
    citations: dict[str, list[str]] = Field(default_factory=dict)


def _employee_lines(problem: ScheduleProblem, assignments: list[Assignment]) -> dict[str, str]:
    shifts = {s.id: s for s in problem.shifts}
    lines: dict[str, str] = {}
    for emp in problem.employees:
        mine = [a for a in assignments if a.employee_id == emp.id]
        hours = sum(shift_hours(shifts[a.shift_id]) for a in mine)
        nights = sum(1 for a in mine if is_night_shift(shifts[a.shift_id]))
        weekends = sum(1 for a in mine if a.date.weekday() >= 5)
        cost = hours * emp.hourly_cost
        lines[emp.id] = (
            f"{emp.id}：{len(mine)} 个班次 / {hours:.1f}h / 夜班 {nights} 个 / "
            f"周末 {weekends} 个 / 成本 {cost:.1f} 元"
        )
    return lines


def _binding(problem: ScheduleProblem, assignments: list[Assignment]) -> list[str]:
    shifts = {s.id: s for s in problem.shifts}
    assigned = Counter((a.date, a.shift_id) for a in assignments)
    minimums: dict[str, int] = {}
    for c in problem.constraints:
        if c.type != "coverage":
            continue
        for shift_id, count in (c.params.get("min_by_shift") or {}).items():
            minimums[shift_id] = max(minimums.get(shift_id, 0), int(count))
    binding: list[str] = []
    tight = 0
    for day in problem.dates():
        for shift in problem.shifts:
            demand = problem.effective_demand(shift, day, minimums)
            if demand <= 0:
                continue
            if assigned[(day, shift.id)] == demand:
                tight += 1
    if tight:
        binding.append(f"覆盖约束处于紧状态：{tight} 个“日期×班次”正好满足需求，没有冗余人力")
    interval_tight = 0
    for c in problem.constraints:
        if c.type != "coverage" or c.params.get("source") != "interval_demand":
            continue
        for day in problem.dates():
            for interval in demand_intervals_for(problem, day):
                if interval.agents_required <= 0:
                    continue
                covering = {
                    (assigned_day, shift.id)
                    for shift, assigned_day in covering_shifts(problem, day, interval)
                }
                if (
                    sum(1 for a in assignments if (a.date, a.shift_id) in covering)
                    == interval.agents_required
                ):
                    interval_tight += 1
    if interval_tight:
        binding.append(f"时间片覆盖处于紧状态：{interval_tight} 个时段正好满足需求，没有冗余人力")
    hours: dict[str, float] = {}
    for a in assignments:
        hours[a.employee_id] = hours.get(a.employee_id, 0.0) + shift_hours(shifts[a.shift_id])
    hard_max_hours = [
        float(c.params["hours"])
        for c in problem.constraints
        if c.type == "max_weekly_hours" and c.level == "hard"
    ]
    employees = {e.id: e for e in problem.employees}
    capped: list[str] = []
    for eid, h in hours.items():
        limit = min([employees[eid].max_weekly_hours, *hard_max_hours])
        if h >= limit - 0.01:
            capped.append(f"{eid}（{h:.1f}h/上限 {limit:g}h）")
    if capped:
        binding.append("以下员工已达到周工时上限：" + "、".join(sorted(capped)))
    return binding


def explain(problem: ScheduleProblem, result: SolveResult) -> Explanation:
    if result.status == "infeasible":
        return Explanation(
            summary="当前约束不可行，未能生成排班。请放宽覆盖需求或调整工时/休息限制。",
            cost={"total": 0.0},
            fairness={},
        )
    if result.status in {"timeout", "cancelled"}:
        return Explanation(
            summary=f"求解未完成（{result.status}），已产出 {len(result.assignments)} 个班次，结果不保证最优。",
            cost={"total": result.metrics.get("cost", 0.0)},
            fairness=result.metrics,
        )
    summary = (
        f"已生成 {len(result.assignments)} 个班次的排班，总人力成本 {result.metrics.get('cost', 0.0):.1f} 元，"
        f"夜班方差 {result.metrics.get('night_variance', 0.0)}，"
        f"求解耗时 {result.solve_time_s:.2f}s，{'已证明最优' if result.optimal else '未证明最优'}。"
    )
    return Explanation(
        summary=summary,
        binding=_binding(problem, result.assignments),
        per_employee=_employee_lines(problem, result.assignments),
        cost={
            "total": result.metrics.get("cost", 0.0),
            "total_hours": result.metrics.get("total_hours", 0.0),
        },
        fairness={
            "night_variance": result.metrics.get("night_variance", 0.0),
            "weekend_variance": result.metrics.get("weekend_variance", 0.0),
            "night_counts": result.metrics.get("night_counts", {}),
        },
        violations=[v.message for v in result.violations],
    )
