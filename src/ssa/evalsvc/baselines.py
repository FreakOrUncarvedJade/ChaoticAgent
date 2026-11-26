import time
from datetime import date

from pydantic import BaseModel, Field

from ssa.constraints.dsl.models import ScheduleProblem
from ssa.evalsvc.metrics import compute_metrics
from ssa.prompts import load_prompt
from ssa.solver.model import Assignment
from ssa.solver.solve import SolveResult, solve

_ASSIGN_SYSTEM = load_prompt("llm_assign.system")
_ASSIGN_USER = load_prompt("llm_assign.user")


class LlmAssignments(BaseModel):
    assignments: list[dict] = Field(default_factory=list)


def greedy_schedule(problem: ScheduleProblem) -> list[Assignment]:
    assignments: list[Assignment] = []
    # 与 solver/constraints.py 一致，用 0.01 小时整数累计，避免浮点漂移。
    units: dict[str, int] = {e.id: 0 for e in problem.employees}
    for day in problem.dates():
        for shift in problem.shifts:
            demand = problem.demand_for(shift, day)
            shift_units = round(problem.hours_of(shift.id) * 100)
            candidates = sorted(
                (
                    e
                    for e in problem.employees
                    if day not in set(e.unavailable)
                    and set(shift.required_skills).issubset(set(e.skills))
                    and units[e.id] + shift_units <= round(e.max_weekly_hours * 100)
                    and not any(a.employee_id == e.id and a.date == day for a in assignments)
                ),
                key=lambda e: e.hourly_cost,
            )
            for emp in candidates[:demand]:
                assignments.append(Assignment(emp.id, day, shift.id))
                units[emp.id] += shift_units
    return assignments


def cp_sat_schedule(problem: ScheduleProblem, time_limit_s: float = 10.0) -> list[Assignment]:
    return solve(problem, time_limit_s=time_limit_s).assignments


def llm_schedule(problem: ScheduleProblem, llm) -> list[Assignment]:
    """同步封装 MockLlm/LlmClient；内部用 asyncio.run，必须在线程中调用（勿在事件循环内）。"""
    import asyncio

    prompt = _ASSIGN_USER.text.format(
        start=problem.horizon.start,
        days=problem.horizon.days,
        employee_ids=[e.id for e in problem.employees],
        shift_ids=[s.id for s in problem.shifts],
    )
    payload = asyncio.run(llm.complete_json(system=_ASSIGN_SYSTEM.text, user=prompt, schema=LlmAssignments))
    valid_employees = {e.id for e in problem.employees}
    valid_shifts = {s.id for s in problem.shifts}
    valid_dates = set(problem.dates())
    out: list[Assignment] = []
    for item in payload.assignments:
        try:
            emp_id = str(item["employee_id"])
            shift_id = str(item["shift_id"])
            day = date.fromisoformat(str(item["date"]))
        except (KeyError, ValueError):
            continue
        if emp_id in valid_employees and shift_id in valid_shifts and day in valid_dates:
            out.append(Assignment(emp_id, day, shift_id))
    return out


def run_baselines(problem: ScheduleProblem, *, llm=None, time_limit_s: float = 10.0) -> list[dict]:
    rows: list[dict] = []

    start = time.perf_counter()
    greedy = greedy_schedule(problem)
    rows.append(
        {
            "method": "greedy",
            "status": "ok",
            "solve_time_s": round(time.perf_counter() - start, 3),
            **compute_metrics(problem, greedy),
        }
    )

    start = time.perf_counter()
    result: SolveResult = solve(problem, time_limit_s=time_limit_s)
    rows.append(
        {
            "method": "cp_sat",
            "status": result.status,
            "solve_time_s": round(time.perf_counter() - start, 3),
            **compute_metrics(problem, result.assignments),
        }
    )

    if llm is not None:
        start = time.perf_counter()
        assignments = llm_schedule(problem, llm)
        rows.append(
            {
                "method": "llm_direct",
                "status": "ok",
                "solve_time_s": round(time.perf_counter() - start, 3),
                **compute_metrics(problem, assignments),
            }
        )
    return rows
