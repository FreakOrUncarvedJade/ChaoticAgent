from typing import Protocol

from ssa.constraints.dsl.models import ScheduleProblem
from ssa.solver.solve import solve


class ConstraintClient(Protocol):
    async def validate(self, problem: ScheduleProblem) -> dict: ...
    async def localize(self, problem: ScheduleProblem) -> dict: ...


class SolverClient(Protocol):
    async def solve(self, problem: ScheduleProblem, *, locked: list, time_limit_s: float) -> dict: ...


class FakeConstraintClient:
    async def validate(self, problem: ScheduleProblem) -> dict:
        from ssa.constraints.validators.semantics import validate_problem

        return validate_problem(problem).model_dump(mode="json")

    async def localize(self, problem: ScheduleProblem) -> dict:
        from ssa.constraints.conflict import localize
        from ssa.solver.solve import is_feasible

        return localize(problem, is_feasible)


class FakeSolverClient:
    def __init__(self, force_infeasible: bool = False) -> None:
        self.force_infeasible = force_infeasible

    async def solve(self, problem: ScheduleProblem, *, locked: list, time_limit_s: float) -> dict:
        if self.force_infeasible:
            return {"status": "infeasible", "assignments": [], "violations": [], "metrics": {}, "message": "不可行"}
        result = solve(problem, time_limit_s=time_limit_s, locked=locked)
        return result.as_dict()
