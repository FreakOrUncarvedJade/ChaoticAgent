import asyncio
from datetime import date
from typing import Protocol

from ssa.constraints.dsl.models import ScheduleProblem
from ssa.solver.model import Assignment
from ssa.solver.solve import solve


class ConstraintClient(Protocol):
    async def validate(self, problem: ScheduleProblem) -> dict: ...
    async def localize(self, problem: ScheduleProblem) -> dict: ...


class SolverClient(Protocol):
    async def solve(self, problem: ScheduleProblem, *, locked: list, time_limit_s: float) -> dict: ...


def _parse_locked(items: list[dict]) -> list[Assignment]:
    # payload 经 JSON 规范化后日期为字符串，需显式还原为 date。
    return [
        Assignment(
            employee_id=str(item["employee_id"]),
            date=date.fromisoformat(str(item["date"])),
            shift_id=str(item["shift_id"]),
        )
        for item in items
    ]


def _validate(problem: ScheduleProblem) -> dict:
    from ssa.constraints.validators.semantics import validate_problem

    return validate_problem(problem).model_dump(mode="json")


def _localize(problem: ScheduleProblem) -> dict:
    from ssa.constraints.conflict import localize
    from ssa.solver.solve import is_feasible

    return localize(problem, is_feasible)


class FakeConstraintClient:
    async def validate(self, problem: ScheduleProblem) -> dict:
        return await asyncio.to_thread(_validate, problem)

    async def localize(self, problem: ScheduleProblem) -> dict:
        return await asyncio.to_thread(_localize, problem)


class FakeSolverClient:
    def __init__(self, force_infeasible: bool = False) -> None:
        self.force_infeasible = force_infeasible

    async def solve(self, problem: ScheduleProblem, *, locked: list, time_limit_s: float) -> dict:
        if self.force_infeasible:
            return {"status": "infeasible", "assignments": [], "violations": [], "metrics": {}, "message": "不可行"}
        result = await asyncio.to_thread(
            solve,
            problem,
            time_limit_s=time_limit_s,
            locked=_parse_locked(locked),
        )
        return result.as_dict()
