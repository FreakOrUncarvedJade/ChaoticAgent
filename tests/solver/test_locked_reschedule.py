from datetime import date

from ssa.constraints.dsl.templates import load_template
from ssa.solver.model import Assignment
from ssa.solver.solve import solve


def test_locked_assignment_is_preserved():
    problem = load_template("call_center")
    locked = [Assignment("E02", date(2026, 12, 7), "morning")]
    result = solve(problem, time_limit_s=10, locked=locked)
    assert result.status in {"optimal", "feasible"}
    assert locked[0] in result.assignments


def test_lock_on_unavailable_employee_is_infeasible():
    problem = load_template("call_center")  # E03 在 2026-12-09 不可用
    locked = [Assignment("E03", date(2026, 12, 9), "morning")]
    result = solve(problem, time_limit_s=10, locked=locked)
    assert result.status == "infeasible"
    assert "E03" not in {a.employee_id for a in result.assignments}


def test_lock_does_not_change_unlocked_employee_capacity():
    problem = load_template("call_center")
    locked = [Assignment("E01", date(2026, 12, 7), "morning")]
    result = solve(problem, time_limit_s=10, locked=locked)
    e01 = [a for a in result.assignments if a.employee_id == "E01"]
    assert any(a.date == date(2026, 12, 7) and a.shift_id == "morning" for a in e01)
