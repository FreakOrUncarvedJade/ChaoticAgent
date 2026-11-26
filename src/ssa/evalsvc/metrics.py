from collections import Counter

from ssa.constraints.dsl.models import ScheduleProblem, shift_hours
from ssa.solver.model import Assignment, is_night_shift
from ssa.solver.solve import compute_basic_metrics
from ssa.solver.verify import verify_solution


def gini(values: list[float]) -> float:
    """基尼系数：0 表示完全均等，越接近 1 表示越集中。

    空列表、全零或总和为 0 时返回 0.0（不除零）；出现负值直接报错，避免把脏数据算成公平。
    """
    if not values:
        return 0.0
    if any(value < 0 for value in values):
        raise ValueError("gini 只接受非负数值")
    total = sum(values)
    if total <= 0:
        return 0.0
    ordered = sorted(values)
    n = len(ordered)
    weighted = sum((index + 1) * value for index, value in enumerate(ordered))
    return round(2 * weighted / (n * total) - (n + 1) / n, 6)


def constraint_prf(predicted: set[str], expected: set[str]) -> dict:
    """约束抽取的精确率/召回率/F1。

    约定：双方都为空视为完全一致（1.0/1.0/1.0）；预测为空而期望非空时全为 0，
    不使用“空预测即满分”这种会掩盖漏抽的约定。
    """
    if not predicted and not expected:
        return {"precision": 1.0, "recall": 1.0, "f1": 1.0}
    hits = len(predicted & expected)
    precision = hits / len(predicted) if predicted else 0.0
    recall = hits / len(expected) if expected else 1.0
    f1 = 0.0 if precision + recall == 0 else 2 * precision * recall / (precision + recall)
    return {"precision": round(precision, 4), "recall": round(recall, 4), "f1": round(f1, 4)}


def feasibility_detection_rate(rows: list[dict], *, method: str = "cp_sat") -> float | None:
    """不可行场景检出率：按场景构造时的 feasible 标记，核对求解器状态是否一致。

    只统计指定方法（默认确定性 cp_sat）的行；没有该方法的行时返回 None，
    由调用方在 notes 里说明原因，禁止用 0 冒充结果。
    """
    considered = [row for row in rows if row.get("method") == method]
    if not considered:
        return None
    correct = sum(
        1
        for row in considered
        if (row["feasible"] and row["status"] in {"optimal", "feasible"})
        or (not row["feasible"] and row["status"] == "infeasible")
    )
    return round(correct / len(considered), 4)


def compute_metrics(problem: ScheduleProblem, assignments: list[Assignment]) -> dict:
    violations = verify_solution(problem, assignments)
    coverage_shortfall = sum(
        max(0, v.details["demand"] - v.details["assigned"])
        for v in violations
        if v.constraint_type == "coverage"
    )
    # 未知员工/班次/超出 horizon 的日期由 verify_solution 记为 reference 违规；
    # 成本与夜班统计必须跳过它们，否则 compute_basic_metrics 会 KeyError，
    # 让“引用错误”这类失败无法计分。
    employees = {e.id for e in problem.employees}
    shifts = {s.id: s for s in problem.shifts}
    dates = set(problem.dates())
    scorable = [
        a for a in assignments if a.employee_id in employees and a.shift_id in shifts and a.date in dates
    ]
    base = compute_basic_metrics(problem, scorable)
    night = sum(1 for a in scorable if is_night_shift(shifts[a.shift_id]))
    weekend = sum(1 for a in scorable if a.date.weekday() >= 5)
    # 公平性口径：每员工总工时与夜班数（含未排班的员工），空岗也计入不均等。
    hours_by_employee = {employee_id: 0.0 for employee_id in employees}
    for a in scorable:
        hours_by_employee[a.employee_id] += shift_hours(shifts[a.shift_id])
    return {
        "hard_violations": len(violations),
        "coverage_shortfall": coverage_shortfall,
        "cost": base["cost"],
        "total_hours": base["total_hours"],
        "night_variance": base["night_variance"],
        "weekend_variance": base["weekend_variance"],
        "gini_total_hours": gini(list(hours_by_employee.values())),
        "gini_night_shifts": gini([float(count) for count in base["night_counts"].values()]),
        "assignments": len(assignments),
        "invalid_references": len(assignments) - len(scorable),
        "night_shifts": night,
        "weekend_shifts": weekend,
        "violation_types": dict(Counter(v.constraint_type for v in violations)),
    }
