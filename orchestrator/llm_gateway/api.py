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

# 渲染后的输入上限：超过即拒绝，避免把超大上下文直接灌给模型。
MAX_INPUT_CHARS = 32000


class UnknownPurpose(ValidationError):
    code = "unknown_purpose"


class CompleteIn(BaseModel):
    purpose: str = Field(min_length=1, max_length=64)
    input: dict = Field(default_factory=dict)


def _invalid_input(field: str, reason: str = "invalid_shape") -> ValidationError:
    return ValidationError("请求 input 结构不合法", details={"field": field, "reason": reason})


def _validate_turn_input(data: dict) -> None:
    team_context = data.get("team_context")
    if team_context is not None and not isinstance(team_context, dict):
        raise _invalid_input("team_context")
    tools = data.get("tools")
    if tools is not None and not isinstance(tools, list):
        raise _invalid_input("tools")
    messages = data.get("messages")
    if messages is None:
        return
    if not isinstance(messages, list):
        raise _invalid_input("messages")
    for message in messages:
        if (
            not isinstance(message, dict)
            or not isinstance(message.get("role"), str)
            or not isinstance(message.get("content"), str)
        ):
            raise _invalid_input("messages")


def render_input(purpose: str, data: dict) -> str:
    if purpose == "supervisor_turn":
        _validate_turn_input(data)
        lines = [
            "团队上下文：" + json.dumps(data.get("team_context") or {}, ensure_ascii=False),
            "可用工具：" + json.dumps(data.get("tools") or [], ensure_ascii=False),
            "对话记录：",
        ]
        for message in data.get("messages") or []:
            lines.append(f"{message.get('role')}: {message.get('content')}")
        rendered = "\n".join(lines)
    else:
        rendered = json.dumps(data, ensure_ascii=False)
    if len(rendered) > MAX_INPUT_CHARS:
        raise _invalid_input("input", "too_large")
    return rendered


def _is_empty_value(value: object) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, dict)):
        return not value
    return False


def _is_empty_output(payload: dict) -> bool:
    """所有字段都没有实际内容时视为空输出：不得拿空对象冒充成功。"""
    return all(_is_empty_value(value) for value in payload.values())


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
    payload = output.model_dump()
    if _is_empty_output(payload):
        raise AssistantUpstreamError(
            "AI 助手暂时不可用，请稍后重试", details={"cause": "empty_output"}
        )
    return {
        "output": payload,
        "model": get_settings().llm_model,
        "prompt_version": purpose.prompt.version,
        "latency_ms": int((time.monotonic() - started) * 1000),
    }