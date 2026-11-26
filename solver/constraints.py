from collections.abc import Iterable

from constraints.dsl.models import (
    Constraint,
    covering_shifts,
    demand_intervals_for,
    parse_hhmm,
    shift_hours,
)
from solver.model import Assignment, SolveContext


def add_base_constraints(ctx: SolveContext) -> None:
    """员工不可用日与班次资质已在 build_model 过滤；此处补齐工时与单班约束。"""
    for emp in ctx.problem.employees:
        terms = [
            var * round(shift_hours(ctx.shift_by_id[sid]) * 100)
            for (eid, _d, sid), var in ctx.x.items()
            if eid == emp.id
        ]
        if terms:
            # 周工时上限（以 0.01 小时为单位避免浮点误差）
            ctx.model.Add(sum(terms) <= round(emp.max_weekly_hours * 100))
        # 每日最多一班（默认硬性，行业模板不会重复声明）
        for day in ctx.dates:
            ctx.model.Add(sum(v for (eid, d, _s), v in ctx.x.items() if eid == emp.id and d == day) <= 1)


def _add_interval_coverage(ctx: SolveContext) -> None:
    """时间片覆盖：每个 30 分钟区间由完整包含它的班次（含前一天跨零点班次）满足。"""
    for day in ctx.dates:
        for interval in demand_intervals_for(ctx.problem, day):
            if interval.agents_required <= 0:
                continue
            covering = {
                (assigned_day, shift.id)
                for shift, assigned_day in covering_shifts(ctx.problem, day, interval)
            }
            variables = [var for (_eid, d, sid), var in ctx.x.items() if (d, sid) in covering]
            # 空集合时 sum([]) >= required 退化为 Add(False)，即该区间不可覆盖 → 不可行
            ctx.model.Add(sum(variables) >= interval.agents_required)


def _add_coverage(ctx: SolveContext, c: Constraint) -> None:
    if c.params.get("source") == "interval_demand":
        _add_interval_coverage(ctx)
        return
    minimums = dict(c.params.get("min_by_shift") or {})
    for day in ctx.dates:
        for shift in ctx.problem.shifts:
            demand = ctx.problem.effective_demand(shift, day, minimums)
            if demand <= 0:
                for (eid, d, sid), var in ctx.x.items():
                    if d == day and sid == shift.id:
                        ctx.model.Add(var == 0)
                continue
            # 当天该班次若无任何可用且有资质的变量，sum([]) >= demand 会退化为 Add(False)，即不可行
            ctx.model.Add(
                sum(v for (eid, d, sid), v in ctx.x.items() if d == day and sid == shift.id) >= demand
            )


def _add_rest(ctx: SolveContext, c: Constraint) -> None:
    """任意两天（i<j）之间的休息间隔都必须满足 min_hours，含隔天与跨夜班次。"""
    min_minutes = float(c.params["min_hours"]) * 60
    end_abs = {}
    for shift in ctx.problem.shifts:
        end = parse_hhmm(shift.end)
        if end <= parse_hhmm(shift.start):
            end += 24 * 60
        end_abs[shift.id] = end
    max_end_abs = max(end_abs.values(), default=0)

    for emp in ctx.problem.employees:
        for i, d1 in enumerate(ctx.dates):
            for j in range(i + 1, len(ctx.dates)):
                gap = (ctx.dates[j] - d1).days
                # 更远日期的理论最短休息只会更长，一旦满足即可停止
                if gap * 24 * 60 - max_end_abs >= min_minutes:
                    break
                for s1 in ctx.problem.shifts:
                    v1 = ctx.x.get((emp.id, d1, s1.id))
                    if v1 is None:
                        continue
                    for s2 in ctx.problem.shifts:
                        v2 = ctx.x.get((emp.id, ctx.dates[j], s2.id))
                        if v2 is None:
                            continue
                        start2_abs = parse_hhmm(s2.start) + gap * 24 * 60
                        if start2_abs - end_abs[s1.id] < min_minutes:
                            ctx.model.Add(v1 + v2 <= 1)


def _add_max_consecutive(ctx: SolveContext, c: Constraint) -> None:
    max_days = int(c.params["max_days"])
    for emp in ctx.problem.employees:
        for start in range(len(ctx.dates) - max_days):
            window = ctx.dates[start : start + max_days + 1]
            ctx.model.Add(
                sum(v for (eid, d, _s), v in ctx.x.items() if eid == emp.id and d in window) <= max_days
            )


def _add_hours_bounds(ctx: SolveContext, c: Constraint) -> None:
    """工时上下限按整个 horizon 累计，与 Task 4 的容量校验口径一致（模板/评测 horizon 为 7 天）。

    不做自然周分桶：跨周 horizon 的累计工时不会在周一清零。
    员工在该 horizon 内没有任何可排班次时，硬性最低工时必然无法满足，显式置为不可行（fail-loud）；
    上限方向或 limit == 0 时维持跳过。
    """
    limit = round(float(c.params["hours"]) * 100)
    for emp in ctx.problem.employees:
        terms = [
            var * round(shift_hours(ctx.shift_by_id[sid]) * 100)
            for (eid, _d, sid), var in ctx.x.items()
            if eid == emp.id
        ]
        if not terms:
            if c.type == "min_weekly_hours" and limit > 0:
                ctx.model.Add(False)
            continue
        if c.type == "max_weekly_hours":
            ctx.model.Add(sum(terms) <= limit)
        else:
            ctx.model.Add(sum(terms) >= limit)


def _add_day_off(ctx: SolveContext, c: Constraint) -> None:
    weekdays = set(c.params.get("days", []))
    if not weekdays:
        return
    for (_emp_id, day, _shift_id), var in ctx.x.items():
        if day.weekday() in weekdays:
            ctx.model.Add(var == 0)


_HANDLERS = {
    "coverage": _add_coverage,
    "rest_between_shifts": _add_rest,
    "max_consecutive_days": _add_max_consecutive,
    "max_weekly_hours": _add_hours_bounds,
    "min_weekly_hours": _add_hours_bounds,
    "required_day_off": _add_day_off,
}


def add_hard_constraints(ctx: SolveContext) -> None:
    for c in ctx.problem.constraints:
        if c.level != "hard":
            continue
        handler = _HANDLERS.get(c.type)
        if handler is not None:
            handler(ctx, c)


def add_locked(ctx: SolveContext, locked: Iterable[Assignment]) -> None:
    """锁定已确认的排班；锁定项不在变量域内（不可用/无资质/已排班）即整体不可行。"""
    for a in locked:
        key = (a.employee_id, a.date, a.shift_id)
        if key not in ctx.x:
            ctx.model.Add(False)
            continue
        ctx.model.Add(ctx.x[key] == 1)
