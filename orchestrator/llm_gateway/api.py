import json
import time

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from common.config import get_settings
from common.errors import AssistantUpstreamError, LlmError, ValidationError
from common.llm import LlmClient
from orchestrator.internal_api import require_service_token
from orchestrator.llm_gateway.purposes import get_purpose

router = APIRouter(prefix="/v1/internal/llm", tags=["internal-llm"])


class UnknownPurpose(ValidationError):
    code = "unknown_purpose"


class CompleteIn(BaseModel):
    purpose: str = Field(min_length=1, max_length=64)
    input: dict = Field(default_factory=dict)


def render_input(purpose: str, data: dict) -> str:
    if purpose == "supervisor_turn":
        lines = [
            "团队上下文：" + json.dumps(data.get("team_context") or {}, ensure_ascii=False),
            "可用工具：" + json.dumps(data.get("tools") or [], ensure_ascii=False),
            "对话记录：",
        ]
        for message in data.get("messages") or []:
            lines.append(f"{message.get('role')}: {message.get('content')}")
        return "\n".join(lines)
    return json.dumps(data, ensure_ascii=False)


@router.post("/complete", dependencies=[Depends(require_service_token)])
async def complete(body: CompleteIn, request: Request) -> dict:
    purpose = get_purpose(body.purpose)
    if purpose is None:
        raise UnknownPurpose("未知的 LLM 用途", details={"purpose": body.purpose})
    llm: LlmClient = request.app.state.deps.llm
    started = time.monotonic()
    try:
        output = await llm.complete_json(
            system=purpose.prompt.text,
            user=render_input(body.purpose, body.input),
            schema=purpose.output,
            temperature=0,
        )
    except LlmError as exc:
        raise AssistantUpstreamError(
            "AI 助手暂时不可用，请稍后重试", details={"cause": exc.code}
        ) from exc
    return {
        "output": output.model_dump(),
        "model": get_settings().llm_model,
        "prompt_version": purpose.prompt.version,
        "latency_ms": int((time.monotonic() - started) * 1000),
    }