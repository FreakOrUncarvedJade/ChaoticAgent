from collections import Counter

from ssa.constraints.dsl.models import ScheduleProblem
from ssa.solver.model import Assignment, is_night_shift
from ssa.solver.solve import compute_basic_metrics
from ssa.solver.verify import verify_solution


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
    return {
        "hard_violations": len(violations),
        "coverage_shortfall": coverage_shortfall,
        "cost": base["cost"],
        "total_hours": base["total_hours"],
        "night_variance": base["night_variance"],
        "weekend_variance": base["weekend_variance"],
        "assignments": len(assignments),
        "invalid_references": len(assignments) - len(scorable),
        "night_shifts": night,
        "weekend_shifts": weekend,
        "violation_types": dict(Counter(v.constraint_type for v in violations)),
    }
