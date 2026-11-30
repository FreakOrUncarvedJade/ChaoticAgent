import time
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from common.db import get_session
from common.errors import ConflictError, NotFoundError
from common.ids import new_id
from common.llm import LlmClient
from common.models import AssistantEditDraft, ScheduleSession, User, utcnow
from constraints.dsl.models import ScheduleProblem
from orchestrator.auth import current_user
from orchestrator.schedule_edit import run_edit_proposal
from orchestrator.template_assistant import AssistantRequest, AssistantResponse, run_assistant
from solver.explain import explain
from solver.model import Assignment
from solver.solve import SolveResult, compute_basic_metrics

router = APIRouter(prefix="/v1/templates/assistant", tags=["assistant"])
session_router = APIRouter(prefix="/v1/sessions", tags=["schedule-edit"])
UserDep = Annotated[User, Depends(current_user)]
SessionDep = Annotated[AsyncSession, Depends(get_session)]

_LIMIT = 30
_WINDOW_S = 60.0
_attempts: dict[str, list[float]] = {}


def reset_assistant_rate_limit() -> None:
    _attempts.clear()


def _check_rate_limit(user_id: str) -> None:
    now = time.monotonic()
    stamps = [stamp for stamp in _attempts.get(user_id, []) if now - stamp < _WINDOW_S]
    if len(stamps) >= _LIMIT:
        _attempts[user_id] = stamps
        raise HTTPException(status_code=429, detail="AI 助手请求过于频繁，请稍后再试")
    stamps.append(now)
    _attempts[user_id] = stamps


@router.post("/next", response_model=AssistantResponse)
async def next_turn(body: AssistantRequest, request: Request, user: UserDep) -> AssistantResponse:
    _check_rate_limit(user.id)
    deps = request.app.state.deps
    llm: LlmClient = deps.llm
    return await run_assistant(body, llm)


class EditIn(BaseModel):
    instruction: str = Field(min_length=1, max_length=500)


def _parse_assignments(items: list[dict]) -> list[Assignment]:
    return [
        Assignment(
            employee_id=item["employee_id"],
            date=date.fromisoformat(item["date"]),
            shift_id=item["shift_id"],
        )
        for item in items
    ]


def _result_gate(record: ScheduleSession) -> tuple[dict, ScheduleProblem, list[Assignment]]:
    gate = record.pending_gate or {}
    if gate.get("gate") != "result" or not gate.get("solution"):
        raise ConflictError(
            "当前没有待审核的排班结果，无法改班", details={"session_id": record.id}
        )
    try:
        problem = ScheduleProblem.model_validate(gate.get("problem") or record.base_problem)
    except PydanticValidationError as exc:
        raise ConflictError("会话缺少可用的排班问题定义，无法改班") from exc
    assignments = _parse_assignments(gate["solution"].get("assignments", []))
    return gate, problem, assignments


async def _get_record(session: AsyncSession, session_id: str) -> ScheduleSession:
    record = await session.get(ScheduleSession, session_id)
    if record is None:
        raise NotFoundError("会话不存在", details={"session_id": session_id})
    return record


@session_router.post("/{session_id}/edits")
async def propose_schedule_edit(
    session_id: str,
    body: EditIn,
    request: Request,
    session: SessionDep,
    user: UserDep,
) -> dict:
    record = await _get_record(session, session_id)
    _gate, problem, assignments = _result_gate(record)
    llm: LlmClient = request.app.state.deps.llm
    outcome = await run_edit_proposal(body.instruction, problem, assignments, llm)
    draft = AssistantEditDraft(
        id=new_id("edt_"),
        session_id=session_id,
        instruction=body.instruction,
        ops=outcome["ops"],
        changes=outcome["changes"],
        solution=outcome["assignments"],
        violations=outcome["violations"],
        status="proposed",
        created_by=user.id,
    )
    session.add(draft)
    await session.commit()
    return {
        "draft_id": draft.id,
        "reply": outcome["reply"],
        "ops": outcome["ops"],
        "changes": outcome["changes"],
        "violations": outcome["violations"],
        "errors": outcome["errors"],
        "preview": outcome["assignments"],
    }


@session_router.post("/{session_id}/edits/{draft_id}/confirm")
async def confirm_schedule_edit(
    session_id: str,
    draft_id: str,
    session: SessionDep,
    _user: UserDep,
) -> dict:
    record = await _get_record(session, session_id)
    draft = await session.get(AssistantEditDraft, draft_id)
    if draft is None or draft.session_id != session_id:
        raise NotFoundError("改班草稿不存在", details={"draft_id": draft_id})
    if draft.status != "proposed":
        raise ConflictError("该改班草稿已处理", details={"status": draft.status})
    gate, problem, _assignments = _result_gate(record)
    if draft.violations:
        raise ConflictError("改班结果违反硬约束，无法应用", details={"violations": draft.violations})
    assignments = _parse_assignments(draft.solution)
    metrics = compute_basic_metrics(problem, assignments)
    metrics["hard_violations"] = 0
    solution = {**gate["solution"], "assignments": draft.solution, "metrics": metrics}
    result = SolveResult.model_validate(solution)
    explanation = explain(problem, result).model_dump(mode="json")
    record.edited_solution = {"solution": solution, "explanation": explanation}
    record.pending_gate = {
        **gate,
        "problem": problem.model_dump(mode="json"),
        "solution": solution,
        "explanation": explanation,
    }
    draft.status = "applied"
    draft.confirmed_at = utcnow()
    await session.commit()
    return {"status": "applied", "solution": solution, "explanation": explanation}


@session_router.post("/{session_id}/edits/{draft_id}/discard")
async def discard_schedule_edit(
    session_id: str,
    draft_id: str,
    session: SessionDep,
    _user: UserDep,
) -> dict:
    draft = await session.get(AssistantEditDraft, draft_id)
    if draft is None or draft.session_id != session_id:
        raise NotFoundError("改班草稿不存在", details={"draft_id": draft_id})
    if draft.status == "proposed":
        draft.status = "discarded"
        await session.commit()
    return {"status": draft.status}