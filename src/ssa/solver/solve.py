import time
from collections.abc import Callable, Sequence
from typing import Literal

from ortools.sat.python import cp_model
from pydantic import BaseModel, Field

from ssa.constraints.dsl.models import ConstraintViolation, ScheduleProblem
from ssa.solver.constraints import add_base_constraints, add_hard_constraints, add_locked
from ssa.solver.model import Assignment, build_model, collect_assignments

SolveStatus = Literal["optimal", "feasible", "infeasible", "timeout", "cancelled"]

_MESSAGES: dict[str, str] = {
    "optimal": "已求到最优解",
    "feasible": "已求到可行解（达到时间上限，未证明最优）",
    "infeasible": "约束不可行，无法生成满足硬约束的排班",
    "timeout": "求解超时，未得到完整解",
    "cancelled": "任务已被取消",
}


class SolveResult(BaseModel):
    status: SolveStatus
    assignments: list[Assignment] = Field(default_factory=list)
    objective: float = 0.0
    optimal: bool = False
    solve_time_s: float = 0.0
    metrics: dict = Field(default_factory=dict)
    violations: list[ConstraintViolation] = Field(default_factory=list)
    message: str = ""

    def as_dict(self) -> dict:
        return self.model_dump(mode="json")


def _result(status: SolveStatus, assignments: list[Assignment], optimal: bool, elapsed: float) -> SolveResult:
    return SolveResult(
        status=status,
        assignments=assignments,
        optimal=optimal,
        solve_time_s=round(elapsed, 3),
        message=_MESSAGES[status],
    )


def solve(
    problem: ScheduleProblem,
    *,
    time_limit_s: float = 30.0,
    locked: Sequence[Assignment] = (),
    weights: object | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> SolveResult:
    """最小求解入口：只建硬约束并求可行解。

    `weights` 预留给 Task 8 的目标函数（权重目标与指标、复核在此阶段尚未接入），
    本阶段接收但不使用；`metrics`/`violations` 同样由 Task 8 填充。
    """
    start = time.perf_counter()
    if cancel_check is not None and cancel_check():
        return _result("cancelled", [], False, time.perf_counter() - start)

    ctx = build_model(problem)
    add_base_constraints(ctx)
    add_hard_constraints(ctx)
    add_locked(ctx, locked)

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = max(0.1, float(time_limit_s))
    solver.parameters.num_search_workers = 4
    solver.parameters.random_seed = 42
    status = solver.Solve(ctx.model)
    elapsed = time.perf_counter() - start

    if status == cp_model.MODEL_INVALID:
        raise ValueError("CP-SAT 模型非法，无法求解")
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        is_optimal = status == cp_model.OPTIMAL
        assignments = collect_assignments(ctx, solver)
        return _result("optimal" if is_optimal else "feasible", assignments, is_optimal, elapsed)
    if status == cp_model.INFEASIBLE:
        return _result("infeasible", [], False, elapsed)
    return _result("timeout", [], False, elapsed)
