from ssa.constraints.dsl.models import ScheduleProblem
from ssa.constraints.validators import Issue, ValidationReport


def validate_syntax(problem: ScheduleProblem) -> ValidationReport:
    issues: list[Issue] = []
    if not problem.shifts:
        issues.append(Issue(code="NO_SHIFTS", severity="error", message="没有任何班次定义"))
    if not problem.employees:
        issues.append(Issue(code="NO_EMPLOYEES", severity="error", message="没有任何员工"))
    if problem.horizon.days < 1:
        issues.append(Issue(code="HORIZON_EMPTY", severity="error", message="排班周期至少 1 天"))
    for idx, shift in enumerate(problem.shifts):
        if shift.demand < 0:
            issues.append(
                Issue(
                    code="DEMAND_NEGATIVE",
                    severity="error",
                    message=f"班次 {shift.id} 的需求人数为负",
                    path=f"shifts[{idx}].demand",
                )
            )
    return ValidationReport(ok=not any(i.severity == "error" for i in issues), issues=issues)
