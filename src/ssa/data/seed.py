from ssa.constraints.dsl.models import ScheduleProblem
from ssa.constraints.dsl.templates import TEMPLATE_NAMES, load_template

SEED_SIZES = (20, 100, 500)


def _expand(problem: ScheduleProblem, size: int) -> ScheduleProblem:
    """把模板扩到指定人数规模；需求（含按星期浮动）按同一比例放大。"""
    if size <= len(problem.employees):
        return problem.model_copy(update={"employees": problem.employees[:size]})
    employees = []
    for i in range(size):
        base = problem.employees[i % len(problem.employees)]
        employees.append(
            base.model_copy(
                update={
                    "id": f"E{i + 1:03d}",
                    "unavailable": [],
                    "preferences": base.preferences.model_copy(deep=True),
                }
            )
        )
    shift_scale = max(1, size // 10)
    shifts = [
        s.model_copy(
            update={
                "demand": s.demand * shift_scale,
                "demand_by_weekday": (
                    {day: demand * shift_scale for day, demand in s.demand_by_weekday.items()}
                    if s.demand_by_weekday
                    else s.demand_by_weekday
                ),
            }
        )
        for s in problem.shifts
    ]
    return problem.model_copy(update={"employees": employees, "shifts": shifts})


def seed_specs() -> list[tuple[str, str, dict]]:
    """固定种子的种子场景清单：(name, template, payload)。"""
    specs: list[tuple[str, str, dict]] = []
    for template in TEMPLATE_NAMES:
        base = load_template(template)
        for size in SEED_SIZES:
            expanded = _expand(base, size)
            specs.append((f"{template}-{size}", template, expanded.model_dump(mode="json")))
    return specs
