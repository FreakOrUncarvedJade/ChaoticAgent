import time
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request

from common.llm import LlmClient
from common.models import User
from orchestrator.auth import current_user
from orchestrator.template_assistant import AssistantRequest, AssistantResponse, run_assistant

router = APIRouter(prefix="/v1/templates/assistant", tags=["assistant"])
UserDep = Annotated[User, Depends(current_user)]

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
