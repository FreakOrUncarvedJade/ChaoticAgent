import asyncio
import json
from typing import Any, Protocol, TypeVar

import httpx
from pydantic import BaseModel
from pydantic import ValidationError as PydanticValidationError

from common.config import Settings, get_settings
from common.errors import LlmError, LlmParseError
from common.trace import trace_span

T = TypeVar("T", bound=BaseModel)


def cached_prompt_tokens(usage: dict[str, Any] | None) -> int:
    """解析各家前缀缓存命中 token：DeepSeek 用 prompt_cache_hit_tokens，
    OpenAI 兼容端点用 prompt_tokens_details.cached_tokens。"""
    if not isinstance(usage, dict):
        return 0
    hit = usage.get("prompt_cache_hit_tokens")
    if isinstance(hit, int) and hit > 0:
        return hit
    details = usage.get("prompt_tokens_details")
    if isinstance(details, dict):
        cached = details.get("cached_tokens")
        if isinstance(cached, int) and cached > 0:
            return cached
    return 0


class LlmClient(Protocol):
    async def complete_json(
        self, *, system: str, user: str, schema: type[T], temperature: float = 0
    ) -> T: ...


class MockLlm:
    def __init__(self, responses: list[dict[str, Any]] | dict[str, Any]) -> None:
        self._responses = list(responses) if isinstance(responses, list) else [responses]
        if not self._responses:
            raise ValueError("MockLlm 至少需要一条预设响应")
        self.calls: list[tuple[str, str]] = []
        self.last_usage: dict[str, Any] | None = None

    async def complete_json(self, *, system: str, user: str, schema: type[T], temperature: float = 0) -> T:
        async with trace_span(
            "llm.complete_json",
            kind="llm",
            attrs={"provider": "mock", "temperature": temperature, "system_prompt": system, "user_prompt": user},
            model="mock",
        ):
            self.calls.append((system, user))
            payload = self._responses.pop(0) if len(self._responses) > 1 else self._responses[0]
            return schema.model_validate(payload)


class OpenAiLlm:
    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout_s: float,
        client: httpx.AsyncClient | None = None,
        provider: str = "openai",
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout_s = timeout_s
        self.provider = provider
        self._client = client
        # 最近一次成功调用的 provider usage，供上层统计 token 消耗。
        self.last_usage: dict[str, Any] | None = None

    async def complete_json(self, *, system: str, user: str, schema: type[T], temperature: float = 0) -> T:
        async with trace_span(
            "llm.complete_json",
            kind="llm",
            attrs={
                "provider": self.provider,
                "temperature": temperature,
                "system_prompt": system,
                "user_prompt": user,
            },
            model=self.model,
        ) as span:
            body: dict[str, Any] = {
                "model": self.model,
                "temperature": temperature,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
            }
            if self.provider == "dashscope":
                body["enable_thinking"] = False
            headers = {"Authorization": f"Bearer {self.api_key}"}
            last_error: Exception | None = None
            for attempt in range(3):
                try:
                    if self._client is not None:
                        resp = await self._client.post(
                            f"{self.base_url}/chat/completions",
                            json=body,
                            headers=headers,
                            timeout=self.timeout_s,
                        )
                    else:
                        async with httpx.AsyncClient(timeout=self.timeout_s) as client:
                            resp = await client.post(
                                f"{self.base_url}/chat/completions", json=body, headers=headers
                            )
                    if resp.status_code >= 500:
                        last_error = LlmError(
                            f"LLM 上游错误 {resp.status_code}",
                            details={"status_code": resp.status_code},
                        )
                    elif resp.status_code >= 400:
                        raise LlmError(
                            f"LLM 请求失败 {resp.status_code}",
                            details={"status_code": resp.status_code},
                        )
                    else:
                        data = resp.json()
                        usage = data.get("usage")
                        self.last_usage = usage if isinstance(usage, dict) else None
                        if isinstance(usage, dict):
                            span.set_usage(
                                model=self.model,
                                prompt_tokens=int(usage.get("prompt_tokens") or 0),
                                completion_tokens=int(usage.get("completion_tokens") or 0),
                            )
                        content = data["choices"][0]["message"]["content"]
                        return schema.model_validate(json.loads(content))
                except LlmError:
                    raise
                except (
                    PydanticValidationError,
                    json.JSONDecodeError,
                    KeyError,
                    TypeError,
                    IndexError,
                ) as exc:
                    last_error = LlmParseError("LLM 返回内容无法解析为期望结构", details={"error": str(exc)})
                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    last_error = LlmError("LLM 请求超时或网络错误", details={"error": str(exc)})
                if attempt < 2:
                    await asyncio.sleep(0.2 if attempt == 0 else 0.6)
            if last_error is None:
                last_error = LlmError("LLM 请求未返回可用结果")
            raise last_error


def build_llm(settings: Settings | None = None) -> LlmClient:
    cfg = settings or get_settings()
    if cfg.llm_provider in {"dashscope", "openai"} and cfg.llm_api_key:
        return OpenAiLlm(
            base_url=cfg.llm_base_url,
            api_key=cfg.llm_api_key,
            model=cfg.llm_model,
            timeout_s=cfg.llm_timeout_s,
            provider=cfg.llm_provider,
        )
    return MockLlm({"note": "mock"})
