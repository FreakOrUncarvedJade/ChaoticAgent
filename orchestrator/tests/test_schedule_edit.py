from datetime import date, timedelta

from common.llm import MockLlm
from constraints.dsl.models import Employee, Horizon, ScheduleProblem, Shift
from orchestrator.schedule_edit import EditOp, apply_ops, run_edit_proposal
from solver.model import Assignment

START = date(2026, 12, 7)
DAY2 = START + timedelta(days=1)


def _problem() -> ScheduleProblem:
    return ScheduleProblem(
        horizon=Horizon(start=START, days=2),
        shifts=[
            Shift(id="morning", start="08:00", end="16:00"),
            Shift(id="night", start="22:00", end="06:00"),
        ],
        employees=[Employee(id="e1"), Employee(id="e2")],
        constraints=[],
    )


def _base() -> list[Assignment]:
    return [
        Assignment("e1", START, "morning"),
        Assignment("e2", START, "night"),
        Assignment("e1", DAY2, "night"),
        Assignment("e2", DAY2, "morning"),
    ]


def _keys(items: list[Assignment]) -> set[tuple]:
    return {(item.employee_id, item.date, item.shift_id) for item in items}


def test_move_reassigns_shift() -> None:
    ops = [EditOp(op="move", employee_id="e1", date="2026-12-07", shift_id="morning", target_shift_id="night")]

    edited, changes, errors = apply_ops(_problem(), _base(), ops)

    assert errors == []
    assert changes[0].op == "move"
    assert ("e1", START, "night") in _keys(edited)
    assert ("e1", START, "morning") not in _keys(edited)
    assert len(edited) == 4


def test_swap_exchanges_two_assignments() -> None:
    ops = [
        EditOp(
            op="swap",
            employee_id="e1",
            date="2026-12-07",
            shift_id="morning",
            target_employee_id="e2",
            target_date="2026-12-07",
            target_shift_id="night",
        )
    ]

    edited, changes, errors = apply_ops(_problem(), _base(), ops)

    assert errors == []
    assert changes[0].op == "swap"
    assert ("e1", START, "night") in _keys(edited)
    assert ("e2", START, "morning") in _keys(edited)


def test_remove_drops_assignment() -> None:
    ops = [EditOp(op="remove", employee_id="e1", date="2026-12-07", shift_id="morning")]

    edited, changes, errors = apply_ops(_problem(), _base(), ops)

    assert errors == []
    assert changes[0].op == "remove"
    assert ("e1", START, "morning") not in _keys(edited)
    assert len(edited) == 3


def test_move_to_occupied_cell_is_rejected() -> None:
    ops = [
        EditOp(
            op="move",
            employee_id="e1",
            date="2026-12-07",
            shift_id="morning",
            target_employee_id="e2",
            target_date="2026-12-07",
            target_shift_id="night",
        )
    ]

    edited, changes, errors = apply_ops(_problem(), _base(), ops)

    assert changes == []
    assert errors and "目标格已有排班" in errors[0]["message"]
    assert _keys(edited) == _keys(_base())


def test_unknown_employee_is_rejected() -> None:
    ops = [EditOp(op="remove", employee_id="ghost", date="2026-12-07", shift_id="morning")]

    _edited, changes, errors = apply_ops(_problem(), _base(), ops)

    assert changes == []
    assert errors and "不存在" in errors[0]["message"]


async def test_run_edit_proposal_applies_valid_ops() -> None:
    llm = MockLlm(
        {
            "reply": "已把 e1 的早班改为夜班",
            "ops": [
                {
                    "op": "move",
                    "employee_id": "e1",
                    "date": "2026-12-07",
                    "shift_id": "morning",
                    "target_shift_id": "night",
                }
            ],
        }
    )

    outcome = await run_edit_proposal("把 e1 周一的早班改成夜班", _problem(), _base(), llm)

    assert outcome["reply"] == "已把 e1 的早班改为夜班"
    assert outcome["changes"][0]["op"] == "move"
    assert {"employee_id": "e1", "date": "2026-12-07", "shift_id": "night"} in outcome["assignments"]
    assert outcome["violations"] == []


async def test_run_edit_proposal_reports_constraint_violations() -> None:
    llm = MockLlm(
        {
            "reply": "已调整",
            "ops": [
                {
                    "op": "move",
                    "employee_id": "e1",
                    "date": "2026-12-07",
                    "shift_id": "morning",
                    "target_employee_id": "e2",
                    "target_shift_id": "morning",
                }
            ],
        }
    )

    outcome = await run_edit_proposal("把早班给 e2", _problem(), _base(), llm)

    assert outcome["changes"]
    assert any(item["constraint_type"] == "max_one_shift_per_day" for item in outcome["violations"])