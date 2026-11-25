import time
from collections.abc import Callable, Sequence
from typing import Literal

from ortools.sat.python import cp_model
from pydantic import BaseModel, Field

from ssa.constraints.dsl.models import ConstraintViolation, ScheduleProblem, shift_hours
from ssa.solver.constraints import add_base_constraints, add_hard_constraints, add_locked
from ssa.solver.model import Assignment, SolveContext, build_model, collect_assignments, is_night_shift
from ssa.solver.objective import ObjectiveWeights, add_objective
from ssa.solver.verify import verify_solution

SolveStatus = Literal["optimal", "feasible", "infeasible", "timeout", "cancelled"]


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


class _StopCallback(cp_model.CpSolverSolutionCallback):
    """发现取消信号即停止搜索，已找到的解仍可回读（部分解保留）。"""

    def __init__(self, cancel_check: Callable[[], bool] | None) -> None:
        super().__init__()
        self._cancel_check = cancel_check
        self.cancelled = False

    def on_solution_callback(self) -> None:
        if self._cancel_check is not None and self._cancel_check():
            self.cancelled = True
            self.StopSearch()


def _variance(values: list[int]) -> float:
    if not values:
        return 0.0
    mean = sum(values) / len(values)
    return round(sum((v - mean) ** 2 for v in values) / len(values), 4)


def compute_basic_metrics(problem: ScheduleProblem, assignments: list[Assignment]) -> dict:
    employees = {e.id: e for e in problem.employees}
    shifts = {s.id: s for s in problem.shifts}
    cost = sum(employees[a.employee_id].hourly_cost * shift_hours(shifts[a.shift_id]) for a in assignments)
    total_hours = sum(shift_hours(shifts[a.shift_id]) for a in assignments)

    night_counts = {eid: 0 for eid in employees}
    weekend_counts = {eid: 0 for eid in employees}
    for a in assignments:
        if is_night_shift(shifts[a.shift_id]):
            night_counts[a.employee_id] += 1
        if a.date.weekday() >= 5:
            weekend_counts[a.employee_id] += 1
    return {
        "cost": round(cost, 2),
        "total_hours": round(total_hours, 2),
        "night_variance": _variance(list(night_counts.values())),
        "weekend_variance": _variance(list(weekend_counts.values())),
        "night_counts": night_counts,
        "weekend_counts": weekend_counts,
    }


_MESSAGES: dict[str, str] = {
    "optimal": "已求到最优解",
    "feasible": "已求到可行解（达到时间上限，未证明最优）",
    "infeasible": "约束不可行，无法生成满足硬约束的排班",
    "timeout": "求解超时，未得到完整解",
    "cancelled": "任务已被取消",
}


def _apply_result(
    problem: ScheduleProblem,
    assignments: list[Assignment],
    status: SolveStatus,
    objective: float,
    optimal: bool,
    elapsed: float,
) -> SolveResult:
    violations = verify_solution(problem, assignments) if assignments else []
    metrics = compute_basic_metrics(problem, assignments)
    metrics["hard_violations"] = len(violations)
    return SolveResult(
        status=status,
        assignments=assignments,
        objective=round(objective, 2),
        optimal=optimal,
        solve_time_s=round(elapsed, 3),
        metrics=metrics,
        violations=violations,
        message=_MESSAGES[status],
    )


def solve(
    problem: ScheduleProblem,
    *,
    time_limit_s: float = 30.0,
    locked: Sequence[Assignment] = (),
    weights: ObjectiveWeights | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> SolveResult:
    """求解入口：建硬约束 + 加权目标，求解后独立复核并汇总指标。"""
    start = time.perf_counter()
    if cancel_check is not None and cancel_check():
        return _apply_result(problem, [], "cancelled", 0.0, False, time.perf_counter() - start)

    ctx: SolveContext = build_model(problem)
    add_base_constraints(ctx)
    add_hard_constraints(ctx)
    add_locked(ctx, locked)
    add_objective(ctx, weights or ObjectiveWeights())

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = max(0.1, float(time_limit_s))
    solver.parameters.num_search_workers = 4
    solver.parameters.random_seed = 42
    callback = _StopCallback(cancel_check)
    status = solver.Solve(ctx.model, callback)
    elapsed = time.perf_counter() - start

    if status == cp_model.MODEL_INVALID:
        raise ValueError("CP-SAT 模型非法，无法求解")
    if callback.cancelled:
        assignments = collect_assignments(ctx, solver) if solver.NumSolutions() > 0 else []
        objective = solver.ObjectiveValue() if assignments else 0.0
        return _apply_result(problem, assignments, "cancelled", objective, False, elapsed)
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        assignments = collect_assignments(ctx, solver)
        is_optimal = status == cp_model.OPTIMAL
        return _apply_result(
            problem,
            assignments,
            "optimal" if is_optimal else "feasible",
            solver.ObjectiveValue(),
            is_optimal,
            elapsed,
        )
    if status == cp_model.INFEASIBLE:
        return _apply_result(problem, [], "infeasible", 0.0, False, elapsed)
    return _apply_result(problem, [], "timeout", 0.0, False, elapsed)


def is_feasible(problem: ScheduleProblem, time_limit_s: float = 3.0) -> bool:
    return solve(problem, time_limit_s=time_limit_s).status in {"optimal", "feasible"}
