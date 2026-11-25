from pydantic import BaseModel

from ssa.constraints.dsl.models import shift_hours
from ssa.solver.model import SolveContext, is_night_shift

COST_SCALE = 1
FAIRNESS_SCALE = 500
PREFERENCE_SCALE = 100
MIN_HOURS_SCALE = 200


class ObjectiveWeights(BaseModel):
    cost: float = 1.0
    fairness: float = 1.0
    preference: float = 1.0
    min_hours: float = 1.0


def _soft_weight(ctx: SolveContext, kind: str, default: float) -> float:
    for c in ctx.problem.constraints:
        if c.type == kind and c.level == "soft":
            return float(c.weight)
    return default


def _fairness_metric(ctx: SolveContext) -> str:
    """soft fairness 的 params.metric 决定均衡口径；未知 metric 按夜班处理。"""
    for c in ctx.problem.constraints:
        if c.type == "fairness" and c.level == "soft":
            if c.params.get("metric") == "weekend_shift_variance":
                return "weekend_shift_variance"
            return "night_shift_variance"
    return "night_shift_variance"


def _soft_min_hours(ctx: SolveContext) -> float | None:
    values = [
        float(c.params["hours"])
        for c in ctx.problem.constraints
        if c.type == "min_weekly_hours" and c.level == "soft"
    ]
    return max(values) if values else None


def add_objective(ctx: SolveContext, weights: ObjectiveWeights) -> dict[str, float]:
    """把加权目标写入模型，返回各惩罚项的最终系数（便于解释与审计）。"""
    terms: list = []
    scales: dict[str, float] = {}

    # 成本：以“分”为单位，避免浮点误差
    cost_weight = round(weights.cost * COST_SCALE)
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
            bound = len(ctx.dates) * len(ctx.problem.shifts)
            upper = ctx.model.NewIntVar(0, bound, "fairness_max")
            lower = ctx.model.NewIntVar(0, bound, "fairness_min")
            for vars_ in counts.values():
                count = sum(vars_)
                ctx.model.Add(upper >= count)
                ctx.model.Add(lower <= count)
            terms.append((upper - lower) * round(fairness_weight))
    scales["fairness"] = fairness_weight

    # 偏好：避开员工不想上的班次、尽量满足希望休息的星期
    pref_weight = weights.preference * _soft_weight(ctx, "preference_satisfaction", 0.0) * PREFERENCE_SCALE
    if pref_weight > 0:
        pref_terms = [
            var
            for (eid, day, sid), var in ctx.x.items()
            if sid in ctx.employee_by_id[eid].preferences.avoid_shifts
            or day.weekday() in ctx.employee_by_id[eid].preferences.preferred_days_off
        ]
        if pref_terms:
            terms.append(sum(pref_terms) * round(pref_weight))
    scales["preference"] = pref_weight

    # 最低工时：目标工时取 max(员工字段, soft min_weekly_hours 约束)，以 0.01 小时为单位
    min_weight = weights.min_hours * MIN_HOURS_SCALE
    if min_weight > 0:
        soft_target = _soft_min_hours(ctx)
        deficits = []
        for emp in ctx.problem.employees:
            target = max(emp.min_weekly_hours, soft_target) if soft_target is not None else emp.min_weekly_hours
            if target <= 0:
                continue
            hours_terms = [
                var * round(shift_hours(ctx.shift_by_id[sid]) * 100)
                for (eid, _day, sid), var in ctx.x.items()
                if eid == emp.id
            ]
            if not hours_terms:
                continue
            target_cents = round(target * 100)
            deficit = ctx.model.NewIntVar(0, target_cents, f"deficit_{emp.id}")
            ctx.model.Add(deficit >= target_cents - sum(hours_terms))
            deficits.append(deficit)
        if deficits:
            terms.append(sum(deficits) * round(min_weight))
    scales["min_hours"] = min_weight

    if terms:
        ctx.model.Minimize(sum(terms))
    return scales
