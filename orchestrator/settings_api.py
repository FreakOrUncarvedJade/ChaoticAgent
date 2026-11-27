import time
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from common.config import get_settings
from common.db import get_session
from common.errors import LlmError, ValidationError
from common.llm import OpenAiLlm
from common.models import AppSetting, User
from common.security import encrypt_secret, mask_secret
from orchestrator.auth import require_admin
from orchestrator.llm_runtime import (
    LLM_SETTING_KEY,
    LlmConfig,
    invalidate_llm_cache,
    load_llm_config,
)

router = APIRouter(prefix="/v1/settings", tags=["settings"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
AdminDep = Annotated[User, Depends(require_admin)]


class LlmSettingsIn(BaseModel):
    provider: Literal["mock", "dashscope", "openai"]
    base_url: str = Field(default="", max_length=300)
    model: str = Field(default="", max_length=120)
    api_key: str | None = Field(default=None, max_length=300)


class _Ping(BaseModel):
    status: str = "ok"


def _payload(row: AppSetting | None) -> dict:
    cfg = get_settings()
    if row is None:
        return {
            "provider": cfg.llm_provider,
            "base_url": cfg.llm_base_url,
            "model": cfg.llm_model,
            "api_key_masked": mask_secret(cfg.llm_api_key),
            "updated_at": None,
        }
    value = row.value or {}
    return {
        "provider": value.get("provider", "mock"),
        "base_url": value.get("base_url", ""),
        "model": value.get("model", ""),
        "api_key_masked": value.get("api_key_masked", ""),
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


@router.get("/llm")
async def get_llm_settings(session: SessionDep, _admin: AdminDep) -> dict:
    return _payload(await session.get(AppSetting, LLM_SETTING_KEY))


@router.put("/llm")
async def save_llm_settings(body: LlmSettingsIn, session: SessionDep, _admin: AdminDep) -> dict:
    cfg = get_settings()
    row = await session.get(AppSetting, LLM_SETTING_KEY)
    current = dict(row.value or {}) if row is not None else {}
    encrypted = str(current.get("api_key_enc") or "")
    masked = str(current.get("api_key_masked") or "")

    if body.api_key:
        encrypted = encrypt_secret(cfg.settings_key, body.api_key)
        masked = mask_secret(body.api_key)
    if body.provider != "mock" and not encrypted:
        raise ValidationError("启用真实模型时必须填写 API Key")
    if body.provider != "mock" and not body.base_url:
        raise ValidationError("启用真实模型时必须填写 Base URL")

    value = {
        "provider": body.provider,
        "base_url": body.base_url,
        "model": body.model,
        "api_key_enc": encrypted,
        "api_key_masked": masked,
    }
    if row is None:
        row = AppSetting(key=LLM_SETTING_KEY, value=value)
        session.add(row)
    else:
        row.value = value
    await session.commit()
    invalidate_llm_cache()
    return _payload(row)


async def _probe(config: LlmConfig, timeout_s: float) -> None:
    client = OpenAiLlm(
        base_url=config.base_url,
        api_key=config.api_key,
        model=config.model,
        timeout_s=timeout_s,
        provider=config.provider,
    )
    await client.complete_json(
        system='Reply with JSON {"status": "ok"} and nothing else.',
        user="ping",
        schema=_Ping,
    )


@router.post("/llm/test")
async def test_llm_settings(session: SessionDep, _admin: AdminDep) -> dict:
    cfg = get_settings()
    config = await load_llm_config(session, use_cache=False)
    if config is None:
        config = LlmConfig(
            provider=cfg.llm_provider,
            base_url=cfg.llm_base_url,
            model=cfg.llm_model,
            api_key=cfg.llm_api_key,
        )
    if config.provider == "mock":
        return {"ok": True, "latency_ms": 0, "model": "mock", "message": "mock 模式无需外部调用"}
    if not config.api_key:
        return {"ok": False, "latency_ms": 0, "model": config.model, "message": "未配置 API Key"}

    started = time.perf_counter()
    try:
        await _probe(config, cfg.llm_timeout_s)
    except LlmError as exc:
        latency = int((time.perf_counter() - started) * 1000)
        return {"ok": False, "latency_ms": latency, "model": config.model, "message": exc.message}
    latency = int((time.perf_counter() - started) * 1000)
    return {"ok": True, "latency_ms": latency, "model": config.model, "message": "连接正常"}
