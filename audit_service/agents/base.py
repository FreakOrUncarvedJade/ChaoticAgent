"""所有 Agent 的 JSON 调用入口：失败时带错误信息修复一次。"""

from typing import TypeVar

from pydantic import BaseModel
from pydantic import ValidationError as PydanticValidationError

from common.errors import LlmError

T = TypeVar("T", bound=BaseModel)


def _failure_hint(schema: type[BaseModel], exc: Exception) -> str:
    """生成字段级修复提示：只回传字段路径与错误说明，不回显模型原始输出。"""
    if isinstance(exc, PydanticValidationError):
        parts: list[str] = []
        for error in exc.errors()[:5]:
            location = ".".join(str(part) for part in error.get("loc", ())) or "<root>"
            parts.append(f"{location}: {error.get('msg', '')}")
        return f"schema={schema.__name__}，字段错误：{'；'.join(parts)}"
    if isinstance(exc, LlmError):
        return f"schema={schema.__name__}，错误：{exc.message}"
    return f"schema={schema.__name__}，错误：{type(exc).__name__}"


async def run_json(llm, *, system: str, user: str, schema: type[T], retries: int = 1) -> T:
    last: Exception | None = None
    for _ in range(retries + 1):
        if last is None:
            prompt = user
        else:
            prompt = f"{user}\n\n上一次输出不合格（{_failure_hint(schema, last)}）。请只输出符合 schema 的 JSON。"
        try:
            return await llm.complete_json(system=system, user=prompt, schema=schema)
        except (LlmError, PydanticValidationError) as exc:
            last = exc
    # 只记录异常类型与 schema 名，避免把模型回显的原文或敏感内容带进错误与日志。
    raise LlmError(
        "审计 Agent 输出无法解析",
        details={"cause": type(last).__name__, "schema": schema.__name__},
    )
