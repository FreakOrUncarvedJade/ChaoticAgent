import time
from dataclasses import dataclass
from typing import TypeVar

from sqlalchemy.ext.asyncio import AsyncSession

from common.config import Settings, get_settings
from common.db import get_session
from common.errors import LlmError
from common.llm import LlmClient, MockLlm, OpenAiLlm, build_llm
from common.models import AppSetting
from common.security import decrypt_secret

T = TypeVar("T")

LLM_SETTING_KEY = "llm"
CACHE_TTL_S = 60.0

_cache: tuple[float, "LlmConfig | None"] | None = None


@dataclass(frozen=True)
class LlmConfig:
    provider: str
    base_url: str
    model: str
    api_key: str


def invalidate_llm_cache() -> None:
    global _cache
    _cache = None


def _parse(value: dict, key: str) -> LlmConfig:
    provider = str(value.get("provider") or "mock")
    encrypted = str(value.get("api_key_enc") or "")
    api_key = decrypt_secret(key, encrypted) if encrypted else ""
    return LlmConfig(
        provider=provider,
        base_url=str(value.get("base_url") or ""),
        model=str(value.get("model") or ""),
        api_key=api_key,
    )


async def load_llm_config(session: AsyncSession, *, use_cache: bool = True) -> LlmConfig | None:
    global _cache
    now = time.monotonic()
    if use_cache and _cache is not None and now - _cache[0] < CACHE_TTL_S:
        return _cache[1]
    row = await session.get(AppSetting, LLM_SETTING_KEY)
    config = _parse(row.value or {}, get_settings().settings_key) if row is not None else None
    _cache = (now, config)
    return config


class DbLlm:
    """Resolve the LLM client from app_settings per call, falling back to environment settings."""

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings or get_settings()
        self.last_usage: dict | None = None

    async def _client(self) -> LlmClient:
        config: LlmConfig | None = None
        async for session in get_session():
            config = await load_llm_config(session)
            break
        if config is None:
            return build_llm(self._settings)
        if config.provider == "mock":
            return MockLlm({"note": "mock"})
        if not config.api_key:
            raise LlmError("LLM 已启用真实 provider 但未配置 API Key")
        return OpenAiLlm(
            base_url=config.base_url,
            api_key=config.api_key,
            model=config.model,
            timeout_s=self._settings.llm_timeout_s,
            provider=config.provider,
        )

    async def complete_json(self, *, system: str, user: str, schema: type[T], temperature: float = 0) -> T:
        client = await self._client()
        result = await client.complete_json(
            system=system, user=user, schema=schema, temperature=temperature
        )
        self.last_usage = getattr(client, "last_usage", None)
        return result
