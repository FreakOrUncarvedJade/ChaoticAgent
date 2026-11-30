"""自然语言改班：把大模型输出收敛为 move/swap/remove 操作，并在服务端独立复核。

大模型只负责“理解指令 + 产出操作”，真正的排班改写与硬约束检查都在本地完成，
避免模型直接改写整份排班导致越权或结构损坏。
"""

import json
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, Field
from pydantic import ValidationError as PydanticValidationError

from common.errors import AssistantUpstreamError, LlmError
from common.llm import LlmClient
from common.prompts import load_prompt
from constraints.dsl.models import ScheduleProblem
from solver.model import Assignment
from solver.verify import verify_solution

_SYSTEM = load_prompt("schedule_edit.system")
_MAX_OPS = 20
_MAX_REPLY = 1000


class EditOp(BaseModel):
    op: Literal["move", "swap", "remove"]
    employee_id: str
    date: str
    shift_id: str
    target_employee_id: str | None = None
    target_date: str | None = None
    target_shift_id: str | None = None


class EditTurn(BaseModel):
    reply: str = ""
    ops: list[Any] = Field(default_factory=list)


class EditChange(BaseModel):
    op: str
    employee_id: str
    date: str
    from_shift_id: str
    to_employee_id: str | None = None
    to_date: str | None = None
    to_shift_id: str | None = None


def _assignment_dict(assignment: Assignment) -> dict[str, str]:
    return {
        "employee_id": assignment.employee_id,
        "date": assignment.date.isoformat(),
        "shift_id": assignment.shift_id,
    }


def _key(assignment: Assignment) -> tuple[str, date, str]:
    return (assignment.employee_id, assignment.date, assignment.shift_id)


def _parse_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def _normalize_ops(
    raw_ops: list[Any], problem: ScheduleProblem
) -> tuple[list[EditOp], list[dict]]:
    employees = {employee.id for employee in problem.employees}
    shifts = {shift.id for shift in problem.shifts}
    dates = {day.isoformat() for day in problem.dates()}
    ops: list[EditOp] = []
    errors: list[dict] = []
    for raw in raw_ops[:_MAX_OPS]:
        try:
            op = EditOp.model_validate(raw)
        except PydanticValidationError:
            errors.append({"op": "invalid", "message": "无法识别的改班操作，已忽略"})
            continue
        if op.employee_id not in employees or op.shift_id not in shifts or op.date not in dates:
            errors.append(
                {
                    "op": op.op,
                    "employee_id": op.employee_id,
                    "date": op.date,
                    "shift_id": op.shift_id,
                    "message": "操作引用了不存在的员工、日期或班次，已忽略",
                }
            )
            continue
        ops.append(op)
    return ops, errors


def apply_ops(
    problem: ScheduleProblem, assignments: list[Assignment], ops: list[EditOp]
) -> tuple[list[Assignment], list[EditChange], list[dict]]:
    """按顺序执行改班操作；单条操作失败只记录错误，不影响其余操作。"""
    employees = {employee.id for employee in problem.employees}
    shifts = {shift.id for shift in problem.shifts}
    horizon = set(problem.dates())
    working = [Assignment(item.employee_id, item.date, item.shift_id) for item in assignments]
    changes: list[EditChange] = []
    errors: list[dict] = []

    def fail(op: EditOp, message: str) -> None:
        errors.append(
            {
                "op": op.op,
                "employee_id": op.employee_id,
                "date": op.date,
                "shift_id": op.shift_id,
                "message": message,
            }
        )

    def occupied(target: Assignment) -> bool:
        return any(_key(item) == _key(target) for item in working)

    for op in ops:
        day = _parse_date(op.date)
        if op.employee_id not in employees:
            fail(op, f"员工 {op.employee_id} 不存在")
            continue
        if op.shift_id not in shifts:
            fail(op, f"班次 {op.shift_id} 不存在")
            continue
        if day is None or day not in horizon:
            fail(op, f"日期 {op.date} 不在排班周期内")
            continue
        source = Assignment(op.employee_id, day, op.shift_id)
        if not occupied(source):
            fail(op, "源排班不存在")
            continue
        if op.op == "remove":
            working = [item for item in working if _key(item) != _key(source)]
            changes.append(
                EditChange(
                    op="remove",
                    employee_id=source.employee_id,
                    date=op.date,
                    from_shift_id=source.shift_id,
                )
            )
            continue

        target_employee = op.target_employee_id or op.employee_id
        target_day = _parse_date(op.target_date) if op.target_date else day
        target_shift = op.target_shift_id or op.shift_id
        if target_employee not in employees:
            fail(op, f"目标员工 {target_employee} 不存在")
            continue
        if target_shift not in shifts:
            fail(op, f"目标班次 {target_shift} 不存在")
            continue
        if target_day is None or target_day not in horizon:
            fail(op, f"目标日期 {op.target_date} 不在排班周期内")
            continue
        target = Assignment(target_employee, target_day, target_shift)

        if op.op == "swap":
            if _key(target) == _key(source):
                fail(op, "源与目标相同，没有可交换的改动")
                continue
            if not occupied(target):
                fail(op, "交换目标排班不存在")
                continue
            swapped_source = Assignment(
                source.employee_id, target.date, target.shift_id
            )
            swapped_target = Assignment(
                target.employee_id, source.date, source.shift_id
            )
            candidate = [
                swapped_source
                if _key(item) == _key(source)
                else swapped_target
                if _key(item) == _key(target)
                else item
                for item in working
            ]
            if len({_key(item) for item in candidate}) != len(candidate):
                fail(op, "交换后出现重复排班，请改用 move")
                continue
            working = candidate
            changes.append(
                EditChange(
                    op="swap",
                    employee_id=source.employee_id,
                    date=op.date,
                    from_shift_id=source.shift_id,
                    to_employee_id=target.employee_id,
                    to_date=target.date.isoformat(),
                    to_shift_id=target.shift_id,
                )
            )
            continue

        # move
        if _key(target) == _key(source):
            fail(op, "目标与源相同，没有可移动的改动")
            continue
        if occupied(target):
            fail(op, "目标格已有排班，请改用 swap")
            continue
        working = [target if _key(item) == _key(source) else item for item in working]
        changes.append(
            EditChange(
                op="move",
                employee_id=source.employee_id,
                date=op.date,
                from_shift_id=source.shift_id,
                to_employee_id=target.employee_id,
                to_date=target.date.isoformat(),
                to_shift_id=target.shift_id,
            )
        )

    working.sort(key=lambda item: (item.date, item.shift_id, item.employee_id))
    return working, changes, errors


def _build_user_prompt(
    instruction: str, problem: ScheduleProblem, assignments: list[Assignment]
) -> str:
    employees = [
        {
            "id": employee.id,
            "skills": employee.skills,
            "unavailable": [day.isoformat() for day in employee.unavailable],
        }
        for employee in problem.employees
    ]
    shifts = [
        {"id": shift.id, "start": shift.start, "end": shift.end} for shift in problem.shifts
    ]
    lines = [
        "员工：" + json.dumps(employees, ensure_ascii=False),
        "班次：" + json.dumps(shifts, ensure_ascii=False),
        "日期：" + json.dumps([day.isoformat() for day in problem.dates()], ensure_ascii=False),
        "当前排班：" + json.dumps([_assignment_dict(item) for item in assignments], ensure_ascii=False),
        "",
        "用户改班指令：",
        instruction.strip(),
    ]
    return "\n".join(lines)


async def run_edit_proposal(
    instruction: str,
    problem: ScheduleProblem,
    assignments: list[Assignment],
    llm: LlmClient,
) -> dict:
    user = _build_user_prompt(instruction, problem, assignments)
    try:
        turn = await llm.complete_json(
            system=_SYSTEM.text, user=user, schema=EditTurn, temperature=0.2
        )
    except LlmError as exc:
        raise AssistantUpstreamError(
            "AI 改班暂时不可用，请稍后重试", details={"cause": exc.code}
        ) from exc

    ops, errors = _normalize_ops(turn.ops, problem)
    edited, changes, apply_errors = apply_ops(problem, assignments, ops)
    errors.extend(apply_errors)
    violations = verify_solution(problem, edited) if ops else []
    reply = turn.reply.strip()[:_MAX_REPLY]
    if not reply:
        reply = "已根据指令生成改班方案，请确认。" if changes else "未能理解改班指令，请换一种说法。"
    return {
        "reply": reply,
        "ops": [op.model_dump() for op in ops],
        "changes": [change.model_dump() for change in changes],
        "assignments": [_assignment_dict(item) for item in edited],
        "violations": [violation.model_dump(mode="json") for violation in violations],
        "errors": errors,
    }