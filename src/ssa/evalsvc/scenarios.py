import hashlib
import math
import random
from typing import Any

from pydantic import BaseModel

from ssa.constraints.dsl.models import Constraint, Employee, ScheduleProblem, Shift, shift_hours
from ssa.constraints.dsl.templates import load_template

CONFLICTS = ("over_demand", "skill_gap", "rest_conflict")

# 休息冲突场景用 4 天窗口 + 48h 休息：7 天时 12h 班次的工时上限（36h）恰好允许
# 3 班，与休息上限重合，无法让“休息规则”成为唯一不可行原因。4 天窗口下 48h
# 休息禁止相邻与隔天组合，仅剩 days {0,3} 可排（每日限 1 班），每人最多 2 班；
# 需求班次数高于 2×size 而总工时仍低于容量，容量预检因此通过。
REST_CONFLICT_HORIZON_DAYS = 4
REST_CONFLICT_MIN_HOURS = 48.0


class ScenarioSpec(BaseModel):
    scenario_id: str
    template: str
    size: int
    seed: int
    feasible: bool
    conflict: str | None = None


def _rng(spec: ScenarioSpec) -> random.Random:
    digest = hashlib.sha256(f"{spec.template}:{spec.size}:{spec.seed}:{spec.conflict}".encode()).hexdigest()
    return random.Random(int(digest[:12], 16))


def _skill_pool(base: ScheduleProblem) -> list[str]:
    return sorted({skill for emp in base.employees for skill in emp.skills})


def _employees(spec: ScenarioSpec) -> list[Employee]:
    rng = _rng(spec)
    base = load_template(spec.template).employees
    out: list[Employee] = []
    for i in range(spec.size):
        proto = base[i % len(base)]
        skills = [] if spec.conflict == "skill_gap" else list(proto.skills)
        out.append(
            Employee(
                id=f"E{i + 1:03d}",
                skills=skills,
                hourly_cost=round(proto.hourly_cost + rng.uniform(-3, 3), 1),
                max_weekly_hours=proto.max_weekly_hours,
                preferences=proto.preferences.model_copy(deep=True),
            )
        )
    return out


def generate_scenario(spec: ScenarioSpec) -> ScheduleProblem:
    base = load_template(spec.template)
    per_shift = max(1, spec.size // (len(base.shifts) * 6))
    # 休息冲突：需求班次数略高于“48h 休息 + 4 天窗口”下每人最多 2 班的上限，
    # 但仍低于工时容量，保证容量预检通过、不可行只由休息规则引起。
    rest_slots = len(base.shifts) * REST_CONFLICT_HORIZON_DAYS
    rest_target = 2 * spec.size + max(4, spec.size // 10)
    rest_per_slot = max(1, math.ceil(rest_target / rest_slots))
    horizon = base.horizon
    if spec.conflict == "rest_conflict":
        horizon = base.horizon.model_copy(update={"days": REST_CONFLICT_HORIZON_DAYS})

    shifts: list[Shift] = []
    for i, shift in enumerate(base.shifts):
        demand = per_shift + (i % 2)
        update: dict[str, Any] = {"demand": demand, "required_skills": list(shift.required_skills)}
        if spec.conflict == "over_demand":
            # 只放大总需求并去掉技能/按周需求，确保唯一错误是 DEMAND_EXCEEDS_CAPACITY。
            update["demand"] = spec.size
            update["required_skills"] = []
            update["demand_by_weekday"] = None
        elif spec.conflict == "rest_conflict":
            update["demand"] = rest_per_slot
            update["demand_by_weekday"] = None
        shifts.append(shift.model_copy(update=update))

    if spec.conflict == "skill_gap":
        pool = _skill_pool(base)
        if pool and not any(s.required_skills for s in shifts):
            # 模板本身不要求技能（如 chain_store）时，注入一个员工实际拥有的技能，
            # 再清空全部员工技能，稳定触发 SKILL_UNCOVERED。
            shifts[0].required_skills = [pool[0]]

    constraints: list[Constraint] = []
    for c in base.constraints:
        if spec.conflict == "rest_conflict" and c.type == "rest_between_shifts":
            constraints.append(
                Constraint(type=c.type, level="hard", params={"min_hours": REST_CONFLICT_MIN_HOURS})
            )
        else:
            constraints.append(c.model_copy(deep=True))

    return ScheduleProblem(
        template=base.template,
        horizon=horizon,
        shifts=shifts,
        employees=_employees(spec),
        constraints=constraints,
    )


def estimate_capacity(problem: ScheduleProblem) -> dict:
    demand_hours = sum(
        problem.demand_for(shift, day) * shift_hours(shift)
        for shift in problem.shifts
        for day in problem.dates()
    )
    capacity_hours = sum(e.max_weekly_hours for e in problem.employees)
    return {"demand_hours": round(demand_hours, 2), "capacity_hours": round(capacity_hours, 2)}


def generate_suite(
    templates: tuple[str, ...] = ("call_center", "chain_store", "hospital"),
    sizes: tuple[int, ...] = (20, 100, 500),
    seeds: tuple[int, ...] = (1, 2, 3),
) -> list[ScenarioSpec]:
    specs: list[ScenarioSpec] = []
    for template in templates:
        for size in sizes:
            for seed in seeds:
                base_id = f"{template}-{size}-{seed}"
                specs.append(
                    ScenarioSpec(
                        scenario_id=f"{base_id}-ok",
                        template=template,
                        size=size,
                        seed=seed,
                        feasible=True,
                    )
                )
                for conflict in CONFLICTS:
                    specs.append(
                        ScenarioSpec(
                            scenario_id=f"{base_id}-{conflict}",
                            template=template,
                            size=size,
                            seed=seed,
                            feasible=False,
                            conflict=conflict,
                        )
                    )
    return specs
