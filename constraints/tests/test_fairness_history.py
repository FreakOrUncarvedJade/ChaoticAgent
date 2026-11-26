import pytest
from pydantic import ValidationError as PydanticValidationError

from constraints.dsl.models import Constraint, ScheduleProblem
from constraints.dsl.templates import load_template
from constraints.validators.semantics import validate_problem


def test_fairness_history_rejects_negative_counts():
    with pytest.raises(PydanticValidationError):
        Constraint(type="fairness", params={"history": {"E01": -1}})


def test_unknown_history_employee_is_a_warning():
    problem = load_template("call_center")
    constraints = [
        Constraint(
            type="fairness",
            level="soft",
            params={"metric": "night_shift_variance", "history": {"E99": 2}},
        ),
        *problem.constraints,
    ]
    updated = ScheduleProblem.model_validate({**problem.model_dump(), "constraints": constraints})
    report = validate_problem(updated)
    codes = {issue.code for issue in report.issues}
    assert "FAIRNESS_HISTORY_UNKNOWN_EMPLOYEE" in codes
    assert report.ok  # 只是警告，不阻断排班
