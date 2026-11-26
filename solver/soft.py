"""INRC-II 风格软约束：把“合同等级”的软规则折算成加权整数目标。

与 ``solver/objective.py`` 的分工：本模块只负责构造“违规单位数”的变量或常量，
目标系数由调用方按 ``SOFT_SCALE × 约束权重`` 统一折算，单位分见 objective 文档。

连续天数的计罚口径（与 INRC-II 官方目标一致）：

- 超出上限：每个“连续 max+1 天全部上班”的窗口计 1 分，长度 L 的 run 恰好计 L-max 分；
- 不足下限：枚举“恰好 k 天（k < min）且两侧都已结束”的 run，计 min-k 分；
- 周期起点/终点的 run 若仍在延伸（长度未知）则不计罚；历史里紧贴边界的 run 通过
  ``prior_runs`` 补入，在其结束后计罚一次（前一周已计过的部分不重复计算）。

``seq`` 的表示：``IntVar`` 表示当天是否“上班”（或“休息”）的变量，
``True`` 表示常量成立（历史边界或必然休息），``None`` 表示常量不成立（当天不可排班）。
"""

from collections import defaultdict
from datetime import date, timedelta
from itertools import pairwise

from ortools.sat.python import cp_model

from constraints.dsl.models import covering_shifts, demand_intervals_for
from solver.model import SolveContext


def _and_lit(model: cp_model.CpModel, lits: list, name: str):
    """所有 literal 同时成立时取 1；空列表返回 None（调用方按“恒成立”处理）。"""
    if not lits:
        return None
    if len(lits) == 1:
        return lits[0]
    both = model.NewBoolVar(name)
    model.AddBoolAnd(lits).OnlyEnforceIf(both)
    model.AddBoolOr([both, *(lit.Not() for lit in lits)])
    return both


def _or_lit(model: cp_model.CpModel, lits: list, name: str):
    """任一 literal 成立时取 1；空列表返回 None。"""
    if not lits:
        return None
    if len(lits) == 1:
        return lits[0]
    any_of = model.NewBoolVar(name)
    model.AddBoolOr(lits).OnlyEnforceIf(any_of)
    model.AddBoolAnd([lit.Not() for lit in lits]).OnlyEnforceIf(any_of.Not())
    return any_of


class _Soft:
    """按需创建“当天是否上班/休息”的布尔量，并在同一约束内复用。"""

    def __init__(self, ctx: SolveContext) -> None:
        self.ctx = ctx
        self.model = ctx.model
        self._by_day: dict[str, dict[date, list]] = {}
        self._worked: dict[tuple[str, date], cp_model.IntVar | None] = {}
        self._off: dict[tuple[str, date], cp_model.IntVar | bool] = {}

    def _day_vars(self, emp_id: str) -> dict[date, list]:
        if emp_id not in self._by_day:
            by_day: dict[date, list] = defaultdict(list)
            for (day, _sid), var in self.ctx.employee_vars(emp_id).items():
                by_day[day].append(var)
            self._by_day[emp_id] = dict(by_day)
        return self._by_day[emp_id]

    def worked(self, emp_id: str, day: date) -> cp_model.IntVar | None:
        key = (emp_id, day)
        if key in self._worked:
            return self._worked[key]
        vars_ = self._day_vars(emp_id).get(day, [])
        var = None
        if vars_:
            var = self.model.NewBoolVar(f"soft_worked_{emp_id}_{day.isoformat()}")
            total = sum(vars_)
            self.model.Add(total >= 1).OnlyEnforceIf(var)
            self.model.Add(total == 0).OnlyEnforceIf(var.Not())
        self._worked[key] = var
        return var

    def off(self, emp_id: str, day: date) -> cp_model.IntVar | bool:
        key = (emp_id, day)
        if key in self._off:
            return self._off[key]
        worked = self.worked(emp_id, day)
        if worked is None:
            self._off[key] = True
            return True
        off = self.model.NewBoolVar(f"soft_off_{emp_id}_{day.isoformat()}")
        self.model.Add(off + worked == 1)
        self._off[key] = off
        return off


def _seq_terms(
    model: cp_model.CpModel,
    seq: list,
    *,
    min_len: int | None,
    max_len: int | None,
    prior_run: int,
    name: str,
) -> list:
    terms: list = []
    if min_len is not None and min_len > 1:
        terms.extend(_min_terms(model, seq, min_len, prior_run, name))
    if max_len is not None:
        terms.extend(_max_terms(model, seq, max_len, prior_run, name))
    return terms


def _min_terms(model: cp_model.CpModel, seq: list, min_len: int, prior_run: int, name: str) -> list:
    prepend = min(max(prior_run, 0), min_len - 1)
    full = [True] * prepend + list(seq)
    n = len(full)
    terms: list = []
    for k in range(1, min_len):
        for i in range(n - k):  # i + k < n：run 右侧已知
            if i + k <= prepend:  # 完全落在历史里：已在上周计罚
                continue
            window = full[i : i + k]
            if any(v is None for v in window):
                continue
            if i == 0:
                if prepend == 0:  # 周期起点且无历史：run 可能向过去延伸
                    continue
                left = None
            else:
                prev = full[i - 1]
                if prev is True:
                    continue  # 窗口从 run 中间开始
                left = None if prev is None else prev.Not()
            nxt = full[i + k]
            if nxt is True:
                continue
            right = None if nxt is None else nxt.Not()
            lits = [v for v in window if v is not True]
            if left is not None:
                lits.append(left)
            if right is not None:
                lits.append(right)
            both = _and_lit(model, lits, f"{name}_short_{i}_{k}")
            if both is not None:
                terms.append(both * (min_len - k))
    return terms


def _max_terms(model: cp_model.CpModel, seq: list, max_len: int, prior_run: int, name: str) -> list:
    # 历史最多补 max_len 天：既覆盖跨边界的超限窗口，又不重复计罚历史里已发生的超限
    prepend = min(max(prior_run, 0), max_len)
    full = [True] * prepend + list(seq)
    n = len(full)
    size = max_len + 1
    terms: list = []
    for i in range(n - size + 1):
        window = full[i : i + size]
        if any(v is None for v in window):
            continue
        lits = [v for v in window if v is not True]
        if not lits:  # 整段都是常量成立：确定违规
            terms.append(1)
            continue
        both = _and_lit(model, lits, f"{name}_long_{i}")
        terms.append(both)
    return terms


def _selected(ctx: SolveContext, employee_ids: list[str]):
    if not employee_ids:
        return ctx.problem.employees
    wanted = set(employee_ids)
    return [emp for emp in ctx.problem.employees if emp.id in wanted]


def _prior_work_run(ctx: SolveContext, emp_id: str) -> int:
    """从 prior_assignments 推导紧贴周期起点的连续工作天数。"""
    worked = {a.date for a in ctx.problem.prior_assignments if a.employee_id == emp_id}
    run = 0
    cursor = ctx.dates[0] - timedelta(days=1)
    while cursor in worked:
        run += 1
        cursor -= timedelta(days=1)
    return run


def _consecutive_workdays(soft: _Soft, params: dict) -> list:
    min_len, max_len = params.get("min"), params.get("max")
    prior_runs = params.get("prior_runs") or {}
    terms: list = []
    for emp in _selected(soft.ctx, params.get("employee_ids") or []):
        prior = prior_runs.get(emp.id)
        if prior is None:
            prior = _prior_work_run(soft.ctx, emp.id)
        seq = [soft.worked(emp.id, day) for day in soft.ctx.dates]
        terms += _seq_terms(
            soft.model, seq, min_len=min_len, max_len=max_len, prior_run=prior, name=f"cwd_{emp.id}"
        )
    return terms


def _consecutive_same_shift(soft: _Soft, params: dict) -> list:
    """连续同班次；``shift_ids`` 非空时视为同一“班次类型”一起计数，为空时逐班次统计。"""
    min_len, max_len = params.get("min"), params.get("max")
    prior_runs = params.get("prior_runs") or {}
    shift_ids = params.get("shift_ids")
    groups = [shift_ids] if shift_ids else [[shift.id] for shift in soft.ctx.problem.shifts]
    terms: list = []
    for emp in _selected(soft.ctx, params.get("employee_ids") or []):
        prior = prior_runs.get(emp.id, 0)
        for index, group in enumerate(groups):
            seq = [
                _or_lit(
                    soft.model,
                    [
                        soft.ctx.x[(emp.id, day, shift_id)]
                        for shift_id in group
                        if (emp.id, day, shift_id) in soft.ctx.x
                    ],
                    f"css_{emp.id}_{index}_{day.isoformat()}",
                )
                for day in soft.ctx.dates
            ]
            terms += _seq_terms(
                soft.model,
                seq,
                min_len=min_len,
                max_len=max_len,
                prior_run=prior,
                name=f"css_{emp.id}_{index}",
            )
    return terms


def _consecutive_days_off(soft: _Soft, params: dict) -> list:
    min_len, max_len = params.get("min"), params.get("max")
    prior_runs = params.get("prior_runs") or {}
    terms: list = []
    for emp in _selected(soft.ctx, params.get("employee_ids") or []):
        seq = [soft.off(emp.id, day) for day in soft.ctx.dates]
        terms += _seq_terms(
            soft.model,
            seq,
            min_len=min_len,
            max_len=max_len,
            prior_run=prior_runs.get(emp.id, 0),
            name=f"cdo_{emp.id}",
        )
    return terms


def _count_bounds(soft: _Soft, params: dict) -> list:
    terms: list = []
    limit_min, limit_max = params.get("min"), params.get("max")
    for emp in _selected(soft.ctx, params.get("employee_ids") or []):
        entries = soft.ctx.employee_vars(emp.id)
        total = sum(entries.values()) if entries else 0
        upper = max(len(entries), limit_min or 0, limit_max or 0)
        if limit_max is not None:
            deficit = soft.model.NewIntVar(0, upper, f"count_max_{emp.id}")
            soft.model.Add(deficit >= total - int(limit_max))
            terms.append(deficit)
        if limit_min is not None:
            deficit = soft.model.NewIntVar(0, upper, f"count_min_{emp.id}")
            soft.model.Add(deficit >= int(limit_min) - total)
            terms.append(deficit)
    return terms


def _weekend_pairs(dates: list[date], days: list[int]) -> list[tuple[date, date]]:
    weekend = (days[0], days[1])
    return [
        (first, second) for first, second in pairwise(dates) if (first.weekday(), second.weekday()) == weekend
    ]


def _complete_weekend(soft: _Soft, params: dict) -> list:
    days = params.get("days") or [5, 6]
    terms: list = []
    for emp in _selected(soft.ctx, params.get("employee_ids") or []):
        for first, second in _weekend_pairs(soft.ctx.dates, days):
            a = soft.worked(emp.id, first)
            b = soft.worked(emp.id, second)
            if a is None and b is None:
                continue
            if a is None:
                terms.append(b)
                continue
            if b is None:
                terms.append(a)
                continue
            both = _and_lit(soft.model, [a, b], f"cw_both_{emp.id}_{first.isoformat()}")
            terms.append(a + b - 2 * both)
    return terms


def _max_working_weekends(soft: _Soft, params: dict) -> list:
    days = params.get("days") or [5, 6]
    limit = int(params["max"])
    history = params.get("history") or {}
    terms: list = []
    for emp in _selected(soft.ctx, params.get("employee_ids") or []):
        indicators: list = []
        for first, second in _weekend_pairs(soft.ctx.dates, days):
            a = soft.worked(emp.id, first)
            b = soft.worked(emp.id, second)
            if a is None and b is None:
                continue
            if a is None:
                indicators.append(b)
                continue
            if b is None:
                indicators.append(a)
                continue
            both = _and_lit(soft.model, [a, b], f"mww_both_{emp.id}_{first.isoformat()}")
            indicators.append(a + b - both)
        previous = int(history.get(emp.id, 0))
        upper = max(len(indicators) + previous, limit)
        deficit = soft.model.NewIntVar(0, upper, f"max_weekends_{emp.id}")
        soft.model.Add(deficit >= sum(indicators) + previous - limit)
        terms.append(deficit)
    return terms


def _optimal_coverage(soft: _Soft, params: dict) -> list:
    problem = soft.ctx.problem
    terms: list = []
    for day in soft.ctx.dates:
        for idx, interval in enumerate(demand_intervals_for(problem, day)):
            if interval.optimal_agents is None:
                continue
            vars_ = [
                var
                for shift, assigned_day in covering_shifts(problem, day, interval)
                for var in soft.ctx.shift_vars(assigned_day, shift.id)
            ]
            deficit = soft.model.NewIntVar(0, interval.optimal_agents, f"optimal_gap_{day.isoformat()}_{idx}")
            soft.model.Add(deficit >= interval.optimal_agents - sum(vars_))
            terms.append(deficit)
    return terms


_HANDLERS = {
    "optimal_coverage": _optimal_coverage,
    "count_bounds": _count_bounds,
    "consecutive_workdays": _consecutive_workdays,
    "consecutive_same_shift": _consecutive_same_shift,
    "consecutive_days_off": _consecutive_days_off,
    "complete_weekend": _complete_weekend,
    "max_working_weekends": _max_working_weekends,
}


def _coef(unit: int, weight: float) -> int:
    coef = round(unit * float(weight))
    if weight > 0 and coef == 0:
        raise ValueError(f"软约束权重过小，无法在整数目标中表达：{weight}")
    return coef


def collect_soft_terms(ctx: SolveContext, unit: int) -> dict[str, list]:
    """按约束类型返回已乘系数的目标项；``unit`` 是“每违规单位”的目标分。"""
    soft = _Soft(ctx)
    out: dict[str, list] = defaultdict(list)
    for c in ctx.problem.constraints:
        if c.level != "soft":
            continue
        handler = _HANDLERS.get(c.type)
        if handler is None:
            continue
        coef = _coef(unit, c.weight)
        if coef == 0:
            continue
        for expr in handler(soft, c.params):
            out[c.type].append(expr * coef)
    return dict(out)
