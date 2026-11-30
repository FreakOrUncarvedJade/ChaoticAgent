import time
from collections.abc import Callable, Sequence
from typing import Literal

from ortools.sat.python import cp_model
from pydantic import BaseModel, Field

from constraints.dsl.models import ConstraintViolation, ScheduleProblem, shift_hours
from solver.constraints import add_base_constraints, add_hard_constraints, add_locked
from solver.model import Assignment, SolveContext, build_model, collect_assignments, is_night_shift
from solver.objective import ObjectiveWeights, add_objective, fairness_history
from solver.symmetry import add_symmetry_breaking, isomorphic_groups
from solver.verify import verify_solution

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
        self.found_solution = False

    def on_solution_callback(self) -> None:
        # 本版 OR-Tools 的 CpSolver 不暴露解的数量，需自行记录是否存在 incumbent
        self.found_solution = True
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
    hours_by_employee = {eid: 0.0 for eid in employees}
    for a in assignments:
        hours_by_employee[a.employee_id] += shift_hours(shifts[a.shift_id])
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
        "hours_by_employee": {
            eid: round(hours, 2) for eid, hours in hours_by_employee.items()
        },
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
    scales: dict[str, float],
    reference: Sequence[Assignment] = (),
    extra_metrics: dict | None = None,
) -> SolveResult:
    violations = verify_solution(problem, assignments) if assignments else []
    metrics = compute_basic_metrics(problem, assignments)
    metrics["hard_violations"] = len(violations)
    metrics["objective_scales"] = scales
    if extra_metrics:
        metrics.update(extra_metrics)
    if reference:
        reference_keys = {(a.employee_id, a.date, a.shift_id) for a in reference}
        assigned_keys = {(a.employee_id, a.date, a.shift_id) for a in assignments}
        metrics["changed_assignments"] = len(reference_keys ^ assigned_keys)
        metrics["reference_assignments"] = len(reference_keys)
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
    reference: Sequence[Assignment] = (),
    symmetry_breaking: bool = False,
) -> SolveResult:
    """求解入口：建硬约束 + 加权目标，求解后独立复核并汇总指标。

    取消语义：在开始搜索前、每次找到新解（回调内）、搜索结束后各轮询一次 ``cancel_check``；
    取消时若已有 incumbent 则回读并复核该部分解，否则返回空排班。
    无任何 incumbent 时，取消最多要等到本次搜索预算用尽才可能返回（CP-SAT 不会在搜索中
    无解地被打断后立即返回），worker 层须据此设计超时。

    时间预算：``time_limit_s`` 是整体上限，建模耗时先从预算中扣除再交给 CP-SAT，
    避免 500 人规模下建模开销把总耗时顶出调用方超时。
    """
    start = time.perf_counter()
    if cancel_check is not None and cancel_check():
        return _apply_result(problem, [], "cancelled", 0.0, False, time.perf_counter() - start, {}, reference)

    ctx: SolveContext = build_model(problem)
    add_base_constraints(ctx)
    add_hard_constraints(ctx)
    add_locked(ctx, locked)
    scales = add_objective(ctx, weights or ObjectiveWeights(), reference)

    extra_metrics: dict = {"model_build_s": round(time.perf_counter() - start, 3)}
    if symmetry_breaking:
        groups = isomorphic_groups(ctx, fairness_history(ctx), reference, locked)
        extra_metrics["isomorphic_groups"] = len(groups)
        extra_metrics["isomorphic_employees"] = sum(len(group) for group in groups)
        extra_metrics["symmetry_constraints"] = add_symmetry_breaking(ctx, groups)

    solver = cp_model.CpSolver()
    remaining = float(time_limit_s) - (time.perf_counter() - start)
    solver.parameters.max_time_in_seconds = max(0.1, remaining)
    solver.parameters.num_search_workers = 4
    solver.parameters.random_seed = 42
    callback = _StopCallback(cancel_check)
    status = solver.Solve(ctx.model, callback)
    elapsed = time.perf_counter() - start

    if status == cp_model.MODEL_INVALID:
        raise ValueError("CP-SAT 模型非法，无法求解")
    # 搜索结束后再查一次：取消信号可能只在最后一次回调之后才出现；
    # 已经得出确定终态（最优/可行/不可行）时不覆盖结果，避免把不可行误报成已取消。
    if (
        not callback.cancelled
        and status not in (cp_model.OPTIMAL, cp_model.FEASIBLE, cp_model.INFEASIBLE)
        and cancel_check is not None
        and cancel_check()
    ):
        callback.cancelled = True
    if callback.cancelled:
        assignments = collect_assignments(ctx, solver) if callback.found_solution else []
        objective = solver.ObjectiveValue() if assignments else 0.0
        return _apply_result(
            problem, assignments, "cancelled", objective, False, elapsed, scales, reference, extra_metrics
        )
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
            scales,
            reference,
            extra_metrics,
        )
    if status == cp_model.INFEASIBLE:
        return _apply_result(problem, [], "infeasible", 0.0, False, elapsed, scales, reference, extra_metrics)
    return _apply_result(problem, [], "timeout", 0.0, False, elapsed, scales, reference, extra_metrics)


def is_feasible(problem: ScheduleProblem, time_limit_s: float = 3.0) -> bool:
    return solve(problem, time_limit_s=time_limit_s).status in {"optimal", "feasible"}
