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
    base = compute_basic_metrics(problem, assignments)
    shifts = {s.id: s for s in problem.shifts}
    night = sum(1 for a in assignments if is_night_shift(shifts[a.shift_id]))
    weekend = sum(1 for a in assignments if a.date.weekday() >= 5)
    return {
        "hard_violations": len(violations),
        "coverage_shortfall": coverage_shortfall,
        "cost": base["cost"],
        "total_hours": base["total_hours"],
        "night_variance": base["night_variance"],
        "weekend_variance": base["weekend_variance"],
        "assignments": len(assignments),
        "night_shifts": night,
        "weekend_shifts": weekend,
        "violation_types": dict(Counter(v.constraint_type for v in violations)),
    }
