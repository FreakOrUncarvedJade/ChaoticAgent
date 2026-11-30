from collections import defaultdict
from collections.abc import Iterable
from datetime import date, timedelta
from itertools import pairwise

from constraints.dsl.models import (
    Constraint,
    PriorAssignment,
    ScheduleProblem,
    covering_shifts,
    demand_intervals_for,
    parse_hhmm,
    shift_hours,
)
from solver.model import Assignment, SolveContext


def add_base_constraints(ctx: SolveContext) -> None:
    """员工不可用日与班次资质已在 build_model 过滤；此处补齐工时与单班约束。"""
    for emp in ctx.problem.employees:
        entries = ctx.employee_vars(emp.id)
        if not entries:
            continue
        # 周工时上限（以 0.01 小时为单位避免浮点误差）
        ctx.model.Add(
            sum(var * round(shift_hours(ctx.shift_by_id[sid]) * 100) for (_d, sid), var in entries.items())
            <= round(emp.max_weekly_hours * 100)
        )
        # 每日最多一班（默认硬性，行业模板不会重复声明）
        by_day: dict[date, list] = defaultdict(list)
        for (day, _sid), var in entries.items():
            by_day[day].append(var)
        for day in ctx.dates:
            day_vars = by_day.get(day)
            if day_vars:
                ctx.model.Add(sum(day_vars) <= 1)


def interval_requirements(problem: ScheduleProblem, day: date) -> dict[frozenset[tuple[date, str]], int]:
    """把同一组覆盖班次的时间片合并为一条需求：变量集合相同，取所需人数最大值等价。

    30 分钟粒度下同一班次内部的时间片覆盖集合完全一致，合并后约束条数从
    “时段数 × 天数”降到“班次覆盖组合数 × 天数”。
    """
    required: dict[frozenset[tuple[date, str]], int] = {}
    for interval in demand_intervals_for(problem, day):
        if interval.agents_required <= 0:
            continue
        covering = frozenset(
            (assigned_day, shift.id) for shift, assigned_day in covering_shifts(problem, day, interval)
        )
        required[covering] = max(required.get(covering, 0), interval.agents_required)
    return required


def interval_caps(problem: ScheduleProblem, day: date) -> dict[frozenset[tuple[date, str]], int]:
    """同一组覆盖班次的日级人数上限：取各区间 max_agents 的最小值（最紧的上限）。"""
    caps: dict[frozenset[tuple[date, str]], int] = {}
    for interval in demand_intervals_for(problem, day):
        if interval.max_agents is None:
            continue
        covering = frozenset(
            (assigned_day, shift.id) for shift, assigned_day in covering_shifts(problem, day, interval)
        )
        caps[covering] = min(caps.get(covering, interval.max_agents), interval.max_agents)
    return caps


def _add_interval_coverage(ctx: SolveContext) -> None:
    """时间片覆盖：每个 30 分钟区间由完整包含它的班次（含前一天跨零点班次）满足。

    上界单独成组：``agents_required=0 & max_agents=0`` 的区间不会有下界需求，
    但仍必须禁止往该班次排人（导入零需求班次时依赖这一点）。
    """
    for day in ctx.dates:
        requirements = interval_requirements(ctx.problem, day)
        caps = interval_caps(ctx.problem, day)
        for covering in {*requirements, *caps}:
            # 空集合时 sum([]) >= required 退化为 Add(False)，即该区间不可覆盖 → 不可行
            variables = [v for key in covering for v in ctx.shift_vars(*key)]
            required = requirements.get(covering, 0)
            if required > 0:
                ctx.model.Add(sum(variables) >= required)
            cap = caps.get(covering)
            if cap is not None:
                ctx.model.Add(sum(variables) <= cap)


def _add_coverage(ctx: SolveContext, c: Constraint) -> None:
    if c.params.get("source") == "interval_demand":
        _add_interval_coverage(ctx)
        return
    minimums = dict(c.params.get("min_by_shift") or {})
    for day in ctx.dates:
        for shift in ctx.problem.shifts:
            demand = ctx.problem.effective_demand(shift, day, minimums)
            variables = ctx.shift_vars(day, shift.id)
            if demand <= 0:
                for var in variables:
                    ctx.model.Add(var == 0)
                continue
            # 当天该班次若无任何可用且有资质的变量，sum([]) >= demand 会退化为 Add(False)，即不可行
            ctx.model.Add(sum(variables) >= demand)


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
    prior_by_emp: dict[str, list] = defaultdict(list)
    for prior in ctx.problem.prior_assignments:
        prior_by_emp[prior.employee_id].append(prior)

    for emp in ctx.problem.employees:
        # 跨周期：历史排班视为常量，当前周期任何排班都必须满足与它的休息间隔
        for prior in prior_by_emp.get(emp.id, ()):
            prior_end_abs = end_abs[prior.shift_id]
            for (day, sid), var in ctx.employee_vars(emp.id).items():
                gap = (day - prior.date).days
                if gap <= 0:
                    continue
                start_abs = parse_hhmm(ctx.shift_by_id[sid].start) + gap * 24 * 60
                if start_abs - prior_end_abs < min_minutes:
                    ctx.model.Add(var == 0)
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
    prior_days: dict[str, set[date]] = defaultdict(set)
    for prior in ctx.problem.prior_assignments:
        prior_days[prior.employee_id].add(prior.date)
    for emp in ctx.problem.employees:
        entries = ctx.employee_vars(emp.id)
        if not entries:
            continue
        by_day: dict[date, list] = defaultdict(list)
        for (day, _sid), var in entries.items():
            by_day[day].append(var)
        for start in range(len(ctx.dates) - max_days):
            window = ctx.dates[start : start + max_days + 1]
            ctx.model.Add(sum(v for day in window for v in by_day.get(day, ())) <= max_days)
        # 跨周期：历史中紧贴 horizon 之前的连续工作日数视为已用天数；
        # 第 t 天（0 基）之前的窗口含 max_days-t 个历史工作日，故前 t+1 天最多排 t 个班。
        boundary_run = 0
        cursor = ctx.dates[0] - timedelta(days=1)
        worked_before = prior_days.get(emp.id, set())
        while cursor in worked_before:
            boundary_run += 1
            cursor -= timedelta(days=1)
        if boundary_run > max_days:
            # 历史本身已超过上限，任何当前排班都无法满足合并口径 → 显式不可行
            ctx.model.Add(False)
            continue
        for t in range(max(0, max_days - boundary_run), min(max_days, len(ctx.dates))):
            window_days = ctx.dates[: t + 1]
            ctx.model.Add(sum(v for day in window_days for v in by_day.get(day, ())) <= t)


def _add_hours_bounds(ctx: SolveContext, c: Constraint) -> None:
    """工时上下限按整个 horizon 累计，与 Task 4 的容量校验口径一致（模板/评测 horizon 为 7 天）。

    不做自然周分桶：跨周 horizon 的累计工时不会在周一清零。
    员工在该 horizon 内没有任何可排班次时，硬性最低工时必然无法满足，显式置为不可行（fail-loud）；
    上限方向或 limit == 0 时维持跳过。
    """
    limit = round(float(c.params["hours"]) * 100)
    for emp in ctx.problem.employees:
        entries = ctx.employee_vars(emp.id)
        if not entries:
            if c.type == "min_weekly_hours" and limit > 0:
                ctx.model.Add(False)
            continue
        terms = [var * round(shift_hours(ctx.shift_by_id[sid]) * 100) for (_d, sid), var in entries.items()]
        if c.type == "max_weekly_hours":
            ctx.model.Add(sum(terms) <= limit)
        else:
            ctx.model.Add(sum(terms) >= limit)


def _add_cost_budget(ctx: SolveContext, c: Constraint) -> None:
    """全周期人力成本硬上限；口径与目标函数成本项一致（hourly_cost × 班次工时，分为单位）。"""
    limit = round(float(c.params["max_cost"]) * 100)
    terms = []
    for (eid, _day, sid), var in ctx.x.items():
        cents = round(ctx.employee_by_id[eid].hourly_cost * shift_hours(ctx.shift_by_id[sid]) * 100)
        if cents:
            terms.append(var * cents)
    if terms:
        ctx.model.Add(sum(terms) <= limit)


def _add_forbidden_successions(ctx: SolveContext, c: Constraint) -> None:
    """相邻两天的班次继任限制；历史最后一天的班次也参与边界判断。"""
    pairs = [(prev, nxt) for prev, nxt in (c.params.get("pairs") or [])]
    last_prior: dict[str, PriorAssignment] = {}
    for prior in ctx.problem.prior_assignments:
        current = last_prior.get(prior.employee_id)
        if current is None or prior.date > current.date:
            last_prior[prior.employee_id] = prior
    first_day = ctx.dates[0]
    for prev, nxt in pairs:
        for emp in ctx.problem.employees:
            boundary = last_prior.get(emp.id)
            if (
                boundary is not None
                and boundary.date == first_day - timedelta(days=1)
                and boundary.shift_id == prev
            ):
                var = ctx.x.get((emp.id, first_day, nxt))
                if var is not None:
                    ctx.model.Add(var == 0)
            for d1, d2 in pairwise(ctx.dates):
                v1 = ctx.x.get((emp.id, d1, prev))
                v2 = ctx.x.get((emp.id, d2, nxt))
                if v1 is not None and v2 is not None:
                    ctx.model.Add(v1 + v2 <= 1)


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
    "cost_budget": _add_cost_budget,
    "required_day_off": _add_day_off,
    "forbidden_successions": _add_forbidden_successions,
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
