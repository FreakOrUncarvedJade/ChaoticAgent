from typing import Annotated, Literal
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from common.config import get_settings
from common.errors import KbNotConfigured, KbUpstreamError, NotFoundError, ValidationError
from common.models import User
from orchestrator.auth import require_admin

router = APIRouter(prefix="/v1/kb", tags=["kb"])
AdminDep = Annotated[User, Depends(require_admin)]
Scope = Literal["admin", "employee"]
_HEADER = "X-SSA-Service-Token"


class DocumentIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    content: str = Field(min_length=1, max_length=200_000)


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


@router.post("/documents")
async def kb_upload(body: DocumentIn, _admin: AdminDep, scope: Scope = "admin") -> dict:
    return await call_kb(
        "POST",
        "/internal/kb/documents",
        {"name": body.name, "content": body.content},
        params=_scope_params(scope),
    )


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