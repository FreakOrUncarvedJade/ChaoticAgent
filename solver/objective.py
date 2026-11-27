"""加权整数目标：把成本、公平、偏好与最低工时折算成同一整数目标值。

量纲约定（写入模型的系数均为整数，单位为“目标分”）：

- 成本：分，即 ``hourly_cost × hours × 100``，系数为 ``weights.cost × 1``；
- 公平：``weights.fairness × soft.weight × 500``，作用于最多与最少班次数量之差；
- 偏好：``weights.preference × soft.weight × 100``，作用于违反偏好的班次数；
- 最低工时：``weights.min_hours × 200``，作用于工时缺口（缺口单位为 0.01 小时）。

``SolveResult.objective`` 是上述各项相加后的加权整数目标值，不是货币金额；
各项最终系数通过 ``metrics["objective_scales"]`` 暴露，供上层解释分项贡献。
"""

from collections import defaultdict
from collections.abc import Iterable, Sequence

from pydantic import BaseModel, Field

from constraints.dsl.models import ScheduleProblem, shift_hours
from solver.model import Assignment, SolveContext, attribute_mismatch, is_night_shift
from solver.soft import collect_soft_terms

COST_SCALE = 1
FAIRNESS_SCALE = 500
PREFERENCE_SCALE = 100
MIN_HOURS_SCALE = 200
# 软约束（INRC-II 契约类）每个违规单位的目标分：乘以约束自身权重
SOFT_SCALE = 100
# 每改动一个“员工×日期×班次”折算的目标分：约为一个 8 小时班次成本的四分之一，
# 既能显著减少无谓改动，又不会为了保留旧表而接受明显更贵的排班。
STABILITY_SCALE = 5000


class ObjectiveWeights(BaseModel):
    cost: float = Field(default=1.0, ge=0)
    fairness: float = Field(default=1.0, ge=0)
    preference: float = Field(default=1.0, ge=0)
    attribute: float = Field(default=1.0, ge=0)
    min_hours: float = Field(default=1.0, ge=0)
    stability: float = Field(default=1.0, ge=0)
    soft: float = Field(default=1.0, ge=0)


def _to_int(value: float, label: str) -> int:
    """把系数折算为整数；正权重被舍入成 0 时显式报错，避免目标项静默失效。"""
    n = round(value)
    if value > 0 and n == 0:
        raise ValueError(f"{label} 权重过小，无法在整数目标中表达")
    return n


def _soft_weight(ctx: SolveContext, kind: str, default: float) -> float:
    for c in ctx.problem.constraints:
        if c.type == kind and c.level == "soft":
            return float(c.weight)
    return default


def fairness_metric(problem: ScheduleProblem) -> str:
    """soft fairness 的 params.metric 决定均衡口径；未知 metric 按夜班处理。"""
    for c in problem.constraints:
        if c.type == "fairness" and c.level == "soft":
            if c.params.get("metric") == "weekend_shift_variance":
                return "weekend_shift_variance"
            return "night_shift_variance"
    return "night_shift_variance"


def _fairness_metric(ctx: SolveContext) -> str:
    return fairness_metric(ctx.problem)


def fairness_counts(
    problem: ScheduleProblem, assignments: Iterable[Assignment], metric: str
) -> dict[str, int]:
    """按公平口径统计每位员工的班次数：night 看班次开始时间，weekend 看排班日期。

    求解器、自动累积历史与消融评测共用同一统计口径，避免多处定义漂移。
    """
    shifts = {s.id: s for s in problem.shifts}
    counts: dict[str, int] = defaultdict(int)
    for a in assignments:
        shift = shifts.get(a.shift_id)
        if shift is None:
            continue
        if metric == "weekend_shift_variance":
            if a.date.weekday() >= 5:
                counts[a.employee_id] += 1
        elif is_night_shift(shift):
            counts[a.employee_id] += 1
    return dict(counts)


def fairness_history(ctx: SolveContext) -> dict[str, int]:
    """soft fairness 携带的上一周期累计次数；没有 History 时为空（行为与旧版一致）。"""
    for c in ctx.problem.constraints:
        if c.type == "fairness" and c.level == "soft":
            return {str(k): int(v) for k, v in (c.params.get("history") or {}).items()}
    return {}


def _soft_min_hours(ctx: SolveContext) -> float | None:
    values = [
        float(c.params["hours"])
        for c in ctx.problem.constraints
        if c.type == "min_weekly_hours" and c.level == "soft"
    ]
    return max(values) if values else None


def _missing_indicator(ctx: SolveContext, vars_: Sequence, name: str):
    """一组变量全为 0 时取 1 的布尔变量，用于未满足正向偏好的惩罚项。"""
    missing = ctx.model.NewBoolVar(name)
    worked = sum(vars_)
    ctx.model.Add(worked >= 1).OnlyEnforceIf(missing.Not())
    ctx.model.Add(worked == 0).OnlyEnforceIf(missing)
    return missing


def add_objective(
    ctx: SolveContext,
    weights: ObjectiveWeights,
    reference: Sequence[Assignment] = (),
) -> dict[str, float]:
    """把加权目标写入模型，返回各惩罚项的最终系数（便于解释与审计）。

    返回的 ``scales`` 即目标分项量纲：成本=分、公平/偏好/最低工时=各自整数系数；
    正权重小到无法在整数目标中表达时抛 ``ValueError``，不做静默清零。
    """
    terms: list = []
    scales: dict[str, float] = {}

    # 成本：以“分”为单位，避免浮点误差
    cost_weight = _to_int(weights.cost * COST_SCALE, "cost")
    if cost_weight > 0:
        cost_terms = []
        for (eid, _day, sid), var in ctx.x.items():
            cents = round(ctx.employee_by_id[eid].hourly_cost * shift_hours(ctx.shift_by_id[sid]) * 100)
            if cents:
                cost_terms.append(var * cents)
        if cost_terms:
            terms.append(sum(cost_terms) * cost_weight)
    scales["cost"] = weights.cost * COST_SCALE

    # 公平：最小化班次数量最多者与最少者之差
    fairness_weight = weights.fairness * _soft_weight(ctx, "fairness", 0.0) * FAIRNESS_SCALE
    if fairness_weight > 0:
        metric = _fairness_metric(ctx)
        counts: dict[str, list] = {eid: [] for eid in ctx.employee_by_id}
        for (eid, day, sid), var in ctx.x.items():
            if metric == "weekend_shift_variance":
                if day.weekday() >= 5:
                    counts[eid].append(var)
            elif is_night_shift(ctx.shift_by_id[sid]):
                counts[eid].append(var)
        counts = {eid: vars_ for eid, vars_ in counts.items() if vars_}
        if counts:
            history = fairness_history(ctx)
            bound = len(ctx.dates) * len(ctx.problem.shifts) + max(history.values(), default=0)
            upper = ctx.model.NewIntVar(0, bound, "fairness_max")
            lower = ctx.model.NewIntVar(0, bound, "fairness_min")
            for eid, vars_ in counts.items():
                # 累积公平：历史累计 + 本周期班次数，避免“上周夜班多的人这周还多”
                count = sum(vars_) + history.get(eid, 0)
                ctx.model.Add(upper >= count)
                ctx.model.Add(lower <= count)
            terms.append((upper - lower) * _to_int(fairness_weight, "fairness"))
    scales["fairness"] = fairness_weight

    # 偏好：避开员工不想上的班次、尽量满足希望休息的星期，并尽量满足正向偏好
    pref_weight = weights.preference * _soft_weight(ctx, "preference_satisfaction", 0.0) * PREFERENCE_SCALE
    if pref_weight > 0:
        avoid_any_day: dict[str, set] = {
            emp.id: set(emp.preferences.avoid_dates) for emp in ctx.problem.employees
        }
        avoid_pairs: dict[str, set[tuple]] = {
            emp.id: {(p.shift_id, p.date) for p in emp.preferences.avoid_date_shifts}
            for emp in ctx.problem.employees
        }
        pref_terms = [
            var
            for (eid, day, sid), var in ctx.x.items()
            if sid in ctx.employee_by_id[eid].preferences.avoid_shifts
            or day.weekday() in ctx.employee_by_id[eid].preferences.preferred_days_off
            or day in avoid_any_day[eid]
            or (sid, day) in avoid_pairs[eid]
        ]
        # 正向偏好只对“已建变量”的班次/日期生效：没资质、不可用或不存在时静默跳过
        for emp in ctx.problem.employees:
            entries = ctx.employee_vars(emp.id)
            if not entries:
                continue
            for shift_id in dict.fromkeys(emp.preferences.wanted_shifts):
                vars_ = [var for (_day, sid), var in entries.items() if sid == shift_id]
                if vars_:
                    pref_terms.append(_missing_indicator(ctx, vars_, f"wanted_shift_{emp.id}_{shift_id}"))
            for day in dict.fromkeys(emp.preferences.wanted_dates):
                vars_ = [var for (entry_day, _sid), var in entries.items() if entry_day == day]
                if vars_:
                    pref_terms.append(
                        _missing_indicator(ctx, vars_, f"wanted_date_{emp.id}_{day.isoformat()}")
                    )
        if pref_terms:
            terms.append(sum(pref_terms) * _to_int(pref_weight, "preference"))
    scales["preference"] = pref_weight

    # 自定义维度：软匹配把每次“属性不一致却被排班”折算为目标罚分
    attr_weight = weights.attribute * _soft_weight(ctx, "attribute_match", 0.0) * PREFERENCE_SCALE
    if attr_weight > 0:
        attr_terms = [
            var
            for (eid, _day, sid), var in ctx.x.items()
            if attribute_mismatch(ctx.employee_by_id[eid], ctx.shift_by_id[sid])
        ]
        if attr_terms:
            terms.append(sum(attr_terms) * _to_int(attr_weight, "attribute_match"))
    scales["attribute_match"] = attr_weight

    # 契约类软约束（覆盖缺口、连续天数、周末、班次数）：每违规单位 = SOFT_SCALE × 约束权重
    soft_unit = _to_int(weights.soft * SOFT_SCALE, "soft")
    if soft_unit > 0:
        groups = collect_soft_terms(ctx, soft_unit)
        soft_terms = [expr for group in groups.values() for expr in group]
        if soft_terms:
            terms.append(sum(soft_terms))
    scales["soft"] = weights.soft * SOFT_SCALE

    # 最低工时：目标工时取 max(员工字段, soft min_weekly_hours 约束)，以 0.01 小时为单位
    min_weight = weights.min_hours * _soft_weight(ctx, "min_weekly_hours", 1.0) * MIN_HOURS_SCALE
    if min_weight > 0:
        soft_target = _soft_min_hours(ctx)
        deficits = []
        for emp in ctx.problem.employees:
            target = (
                max(emp.min_weekly_hours, soft_target) if soft_target is not None else emp.min_weekly_hours
            )
            if target <= 0:
                continue
            entries = ctx.employee_vars(emp.id)
            if not entries:
                continue
            hours_terms = [
                var * round(shift_hours(ctx.shift_by_id[sid]) * 100) for (_d, sid), var in entries.items()
            ]
            if not hours_terms:
                continue
            target_cents = round(target * 100)
            deficit = ctx.model.NewIntVar(0, target_cents, f"deficit_{emp.id}")
            ctx.model.Add(deficit >= target_cents - sum(hours_terms))
            deficits.append(deficit)
        if deficits:
            terms.append(sum(deficits) * _to_int(min_weight, "min_hours"))
    scales["min_hours"] = min_weight

    # 稳定性：与参考表（上一版/已发布）的汉明距离，越少改动越好
    stability_weight = _to_int(weights.stability * STABILITY_SCALE, "stability")
    if stability_weight > 0 and reference:
        reference_keys = {(a.employee_id, a.date, a.shift_id) for a in reference}
        stability_terms = [
            stability_weight * (1 - var) if key in reference_keys else stability_weight * var
            for key, var in ctx.x.items()
        ]
        if stability_terms:
            terms.append(sum(stability_terms))
    scales["stability"] = weights.stability * STABILITY_SCALE

    if terms:
        ctx.model.Minimize(sum(terms))
    return scales
