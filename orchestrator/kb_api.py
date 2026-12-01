import hashlib
import re
from datetime import timedelta
from typing import Annotated, Literal
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from common.audit_settings import get_budget, today_usage
from common.audit_status import IN_FLIGHT_STATUSES
from common.config import get_settings
from common.db import get_session
from common.errors import (
    ConflictError,
    KbNotConfigured,
    KbUpstreamError,
    NotFoundError,
    ValidationError,
)
from common.ids import new_id
from common.jobs import create_job
from common.models import DocAudit, User, utcnow
from common.ratelimit import kb_upload_limiter
from orchestrator.auth import require_admin

router = APIRouter(prefix="/v1/kb", tags=["kb"])
AdminDep = Annotated[User, Depends(require_admin)]
SessionDep = Annotated[AsyncSession, Depends(get_session)]
Scope = Literal["admin", "employee"]
_HEADER = "X-SSA-Service-Token"
_SAFE_MD = re.compile(r"^[^./\\][^/\\]*\.md$")


class DocumentIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    content: str = Field(min_length=1, max_length=200_000)


def _validate_name(name: str) -> str:
    cleaned = name.strip()
    if "\x00" in cleaned or not _SAFE_MD.fullmatch(cleaned):
        raise ValidationError("仅支持上传 .md 文档，文件名不得包含路径分隔符")
    return cleaned


async def _in_flight_exists(session: AsyncSession, scope: str, name: str) -> bool:
    found = await session.scalar(
        select(DocAudit.id)
        .where(
            DocAudit.scope == scope,
            DocAudit.name == name,
            DocAudit.status.in_(IN_FLIGHT_STATUSES),
        )
        .limit(1)
    )
    return found is not None


async def call_kb(
    method: str, path: str, body: dict | None = None, *, params: dict | None = None
) -> dict:
    # 浏览器只与主服务交互；服务令牌仅在后端注入，避免暴露给前端。
    settings = get_settings()
    if not settings.kb_url:
        raise KbNotConfigured("知识库未配置")
    if not settings.service_token:
        raise KbNotConfigured("知识库服务令牌未配置")
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.request(
                method,
                f"{settings.kb_url.rstrip('/')}{path}",
                json=body,
                headers={_HEADER: settings.service_token},
                params=params,
            )
    except httpx.HTTPError as exc:
        raise KbUpstreamError("知识库暂时不可用", details={"cause": type(exc).__name__}) from exc
    if resp.status_code == 404:
        raise NotFoundError("文档不存在")
    if resp.status_code == 422:
        raise ValidationError("知识库请求无效")
    if resp.status_code >= 400:
        raise KbUpstreamError("知识库暂时不可用", details={"status": resp.status_code})
    return resp.json()


def _scope_params(scope: Scope) -> dict | None:
    # 默认管理端不附加参数，保持与既有 KB 服务的调用约定一致。
    return None if scope == "admin" else {"scope": scope}


@router.get("/status")
async def kb_status(_admin: AdminDep, scope: Scope = "admin") -> dict:
    return await call_kb("GET", "/healthz", params=_scope_params(scope))


@router.get("/documents")
async def kb_documents(_admin: AdminDep, scope: Scope = "admin") -> dict:
    return await call_kb("GET", "/internal/kb/documents", params=_scope_params(scope))


@router.post("/documents", status_code=202)
async def kb_upload(
    body: DocumentIn,
    _admin: AdminDep,
    session: SessionDep,
    scope: Scope = "admin",
) -> dict:
    """上传文档改为提交审计任务：校验通过后落审计行与 Job，由 audit_service 消费。"""
    kb_upload_limiter.check(_admin.username)
    name = _validate_name(body.name)
    if "\x00" in body.content:
        raise ValidationError("文档内容包含非法字符")
    if "\ufffd" in body.content:
        raise ValidationError("文档编码必须为 UTF-8")
    if await _in_flight_exists(session, scope, name):
        raise ConflictError("同名文档正在审计中")

    audit = DocAudit(
        id=new_id("aud_"),
        scope=scope,
        name=name,
        content_hash=hashlib.sha256(body.content.encode("utf-8")).hexdigest(),
        content=body.content,
        created_by=_admin.username,
    )
    session.add(audit)
    try:
        # 预检到写入之间仍可能被并发请求插队，先 flush 让 (scope, name) 局部唯一索引兜底。
        await session.flush()
    except IntegrityError as exc:
        await session.rollback()
        raise ConflictError("同名文档正在审计中") from exc

    budget = await get_budget(session)
    if await today_usage(session) >= budget.daily_token_budget:
        # 当日预算已耗尽：直接进入人工复核，不消耗 Agent 预算。
        audit.status = "needs_review"
        audit.stage = "pending"
        audit.budget_exceeded = True
        audit.finished_at = utcnow()
        await session.commit()
        return {"audit_id": audit.id, "status": audit.status}

    await create_job(
        session,
        kind="doc_audit",
        payload={"audit_id": audit.id},
        deadline_at=utcnow() + timedelta(seconds=get_settings().audit_deadline_s),
    )
    await session.commit()
    return {"audit_id": audit.id, "status": "pending"}


@router.delete("/documents/{name}")
async def kb_delete(name: str, _admin: AdminDep, scope: Scope = "admin") -> dict:
    return await call_kb(
        "DELETE",
        f"/internal/kb/documents/{quote(name, safe='')}",
        params=_scope_params(scope),
    )


@router.post("/reindex")
async def kb_reindex(_admin: AdminDep, scope: Scope = "admin") -> dict:
    return await call_kb("POST", "/internal/kb/reindex", params=_scope_params(scope))