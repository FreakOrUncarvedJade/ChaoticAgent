from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from common.db import get_session
from common.errors import NotFoundError
from common.models import AppSetting, EmployeeRagQuota, RagUsageLog, User
from orchestrator.auth import current_user, require_admin
from orchestrator.rag import settings as rag_settings
from orchestrator.rag.quota import (
    DAY_TZ,
    aware,
    daily_limit_for,
    quota_payload,
    used_tokens_today,
)
from orchestrator.rag.service import ask_question

router = APIRouter(prefix="/v1/rag", tags=["rag"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
UserDep = Annotated[User, Depends(current_user)]
AdminDep = Annotated[User, Depends(require_admin)]

QUESTION_MAX = 100


class AskIn(BaseModel):
    question: str = Field(min_length=1, max_length=QUESTION_MAX)

    @field_validator("question")
    @classmethod
    def _strip(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("问题不能为空")
        return text


class RagSettingsIn(BaseModel):
    enabled: bool
    daily_token_limit: int = Field(ge=1, le=10_000_000)


class RagQuotaIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    daily_token_limit: int | None = Field(default=None, ge=1, le=10_000_000)


@router.post("/ask")
async def ask(body: AskIn, session: SessionDep, user: UserDep) -> dict:
    return await ask_question(session, user, body.question)


@router.get("/quota")
async def my_quota(session: SessionDep, user: UserDep) -> dict:
    config = await rag_settings.load_settings(session)
    limit = await daily_limit_for(session, user.id, config.daily_token_limit)
    used = await used_tokens_today(session, user.id)
    return quota_payload(enabled=config.enabled, daily_limit=limit, used_today=used)


@router.get("/history")
async def history(
    session: SessionDep,
    user: UserDep,
    limit: int = Query(20, ge=1, le=100),
) -> list[dict]:
    rows = (
        await session.scalars(
            select(RagUsageLog)
            .where(RagUsageLog.user_id == user.id)
            .order_by(RagUsageLog.created_at.desc(), RagUsageLog.id.desc())
            .limit(limit)
        )
    ).all()
    return [
        {
            "id": row.id,
            "question": row.question,
            "answer": row.answer,
            "citations": row.citations or [],
            "prompt_tokens": row.prompt_tokens,
            "completion_tokens": row.completion_tokens,
            "estimated": bool(row.estimated),
            "created_at": aware(row.created_at).isoformat(),
        }
        for row in rows
    ]


@router.get("/admin/settings")
async def admin_get_settings(session: SessionDep, _admin: AdminDep) -> dict:
    config = await rag_settings.load_settings(session)
    row = await session.get(AppSetting, rag_settings.RAG_SETTING_KEY)
    return {
        "enabled": config.enabled,
        "daily_token_limit": config.daily_token_limit,
        "updated_at": row.updated_at.isoformat() if row is not None and row.updated_at else None,
    }


@router.put("/admin/settings")
async def admin_save_settings(body: RagSettingsIn, session: SessionDep, _admin: AdminDep) -> dict:
    config = await rag_settings.save_settings(
        session, enabled=body.enabled, daily_token_limit=body.daily_token_limit
    )
    return {
        "enabled": config.enabled,
        "daily_token_limit": config.daily_token_limit,
        "updated_at": datetime.now(UTC).isoformat(),
    }


@router.get("/admin/quotas")
async def admin_list_quotas(session: SessionDep, _admin: AdminDep) -> dict:
    config = await rag_settings.load_settings(session)
    users = (await session.scalars(select(User).order_by(User.username))).all()
    overrides = {
        row.user_id: row.daily_token_limit
        for row in (await session.scalars(select(EmployeeRagQuota))).all()
    }
    items = []
    for user in users:
        override = overrides.get(user.id)
        limit = override if override is not None else config.daily_token_limit
        used = await used_tokens_today(session, user.id)
        items.append(
            {
                "user_id": user.id,
                "username": user.username,
                "daily_token_limit": override,
                "effective_limit": limit,
                "used_today": used,
                "remaining": max(0, limit - used),
            }
        )
    return {"daily_limit": config.daily_token_limit, "items": items}


@router.put("/admin/quotas")
async def admin_set_quota(body: RagQuotaIn, session: SessionDep, _admin: AdminDep) -> dict:
    user = await session.scalar(select(User).where(User.username == body.username))
    if user is None:
        raise NotFoundError("员工不存在", details={"username": body.username})
    row = await session.get(EmployeeRagQuota, user.id)
    if body.daily_token_limit is None:
        if row is not None:
            await session.delete(row)
    elif row is None:
        session.add(
            EmployeeRagQuota(user_id=user.id, daily_token_limit=body.daily_token_limit)
        )
    else:
        row.daily_token_limit = body.daily_token_limit
    await session.commit()
    return {"username": user.username, "daily_token_limit": body.daily_token_limit}


@router.get("/admin/usage")
async def admin_usage(
    session: SessionDep,
    _admin: AdminDep,
    days: int = Query(7, ge=1, le=90),
) -> dict:
    today = datetime.now(UTC).astimezone(DAY_TZ).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    first_day = today - timedelta(days=days - 1)
    start = first_day.astimezone(UTC)
    rows = (
        await session.execute(
            select(
                RagUsageLog.created_at,
                RagUsageLog.prompt_tokens,
                RagUsageLog.completion_tokens,
            ).where(RagUsageLog.created_at >= start)
        )
    ).all()
    buckets = {
        (first_day + timedelta(days=offset)).date().isoformat(): {"requests": 0, "tokens": 0}
        for offset in range(days)
    }
    for created_at, prompt_tokens, completion_tokens in rows:
        key = aware(created_at).astimezone(DAY_TZ).date().isoformat()
        bucket = buckets.get(key)
        if bucket is not None:
            bucket["requests"] += 1
            bucket["tokens"] += int(prompt_tokens) + int(completion_tokens)
    series = [{"date": key, **value} for key, value in buckets.items()]
    return {
        "total_requests": sum(item["requests"] for item in series),
        "total_tokens": sum(item["tokens"] for item in series),
        "days": series,
    }