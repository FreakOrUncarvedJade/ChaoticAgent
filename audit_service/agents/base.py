"""所有 Agent 的 JSON 调用入口：失败时带错误信息修复一次。"""

from typing import TypeVar

from pydantic import BaseModel
from pydantic import ValidationError as PydanticValidationError

from common.errors import LlmError

T = TypeVar("T", bound=BaseModel)


async def run_json(llm, *, system: str, user: str, schema: type[T], retries: int = 1) -> T:
    last: Exception | None = None
    for _ in range(retries + 1):
        prompt = user if last is None else f"{user}\n\n上一次输出不合格：{last}。请只输出符合 schema 的 JSON。"
        try:
            return await llm.complete_json(system=system, user=prompt, schema=schema)
        except (LlmError, PydanticValidationError) as exc:
            last = exc
    # 只记录异常类型，避免把模型回显的原文或敏感内容带进错误与日志。
    raise LlmError("审计 Agent 输出无法解析", details={"cause": type(last).__name__})
