from typing import Annotated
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
_HEADER = "X-SSA-Service-Token"


class DocumentIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    content: str = Field(min_length=1, max_length=200_000)


async def _call(method: str, path: str, body: dict | None = None) -> dict:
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


@router.get("/status")
async def kb_status(_admin: AdminDep) -> dict:
    return await _call("GET", "/healthz")


@router.get("/documents")
async def kb_documents(_admin: AdminDep) -> dict:
    return await _call("GET", "/internal/kb/documents")


@router.post("/documents")
async def kb_upload(body: DocumentIn, _admin: AdminDep) -> dict:
    return await _call(
        "POST",
        "/internal/kb/documents",
        {"name": body.name, "content": body.content},
    )


@router.delete("/documents/{name}")
async def kb_delete(name: str, _admin: AdminDep) -> dict:
    return await _call("DELETE", f"/internal/kb/documents/{quote(name, safe='')}")


@router.post("/reindex")
async def kb_reindex(_admin: AdminDep) -> dict:
    return await _call("POST", "/internal/kb/reindex")