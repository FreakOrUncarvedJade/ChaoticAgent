import hashlib
import math
import random

from pydantic import BaseModel

from ssa.constraints.dsl.models import Constraint, Employee, ScheduleProblem, Shift, shift_hours
from ssa.constraints.dsl.templates import load_template

CONFLICTS = ("over_demand", "skill_gap", "rest_conflict")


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


def _employees(spec: ScenarioSpec) -> list[Employee]:
    rng = _rng(spec)
    base = load_template(spec.template).employees
    out: list[Employee] = []
    for i in range(spec.size):
        proto = base[i % len(base)]
        skills = list(proto.skills)
        if spec.conflict == "skill_gap":
            skills = []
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
    shifts: list[Shift] = []
    per_shift = max(1, spec.size // (len(base.shifts) * 6))
    for i, shift in enumerate(base.shifts):
        demand = per_shift + (i % 2)
        if spec.conflict == "over_demand":
            demand = spec.size * 2
        update: dict = {
            "demand": demand,
            "required_skills": [] if spec.conflict == "skill_gap" else shift.required_skills,
        }
        if spec.conflict == "rest_conflict":
            # 24h 休息只禁止相邻两天连排，20 人仍能隔天上班（约 3.85 班/人）。
            # 需求必须超过这个上限、又不触发容量预检，才能让“休息规则”成为唯一不可行原因。
            update["demand"] = max(demand, math.ceil(spec.size * 0.3))
            update["demand_by_weekday"] = None
        shifts.append(shift.model_copy(update=update))
    constraints: list[Constraint] = []
    for c in base.constraints:
        if spec.conflict == "rest_conflict" and c.type == "rest_between_shifts":
            constraints.append(Constraint(type=c.type, level="hard", params={"min_hours": 24}))
        else:
            constraints.append(c.model_copy(deep=True))
    if spec.conflict == "skill_gap" and spec.template == "call_center":
        shifts[0].required_skills = ["L2"]
        for emp in _employees(spec):
            emp.skills = ["L1"]
    return ScheduleProblem(
        template=base.template,
        horizon=base.horizon,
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
