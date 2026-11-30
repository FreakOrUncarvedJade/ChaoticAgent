import hashlib
import json
from datetime import date

import httpx
from fastapi import HTTPException

from common.config import get_settings
from common.errors import NotFoundError, UpstreamError, ValidationError


class WorkforceUnavailable(UpstreamError):
    code, http_status = "workforce_unavailable", 503


class WorkforcePublishFailed(UpstreamError):
    code, http_status = "workforce_publish_failed", 502


async def fetch_snapshot(team_id: str, start: date, days: int) -> dict:
    """Fetch the team roster snapshot from the workforce service."""
    settings = get_settings()
    if not settings.workforce_url:
        raise WorkforceUnavailable(
            "workforce 服务未配置", details={"code": "workforce_not_configured"}
        )
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(
                f"{settings.workforce_url}/internal/snapshot",
                params={"team_id": team_id, "start": start.isoformat(), "days": days},
                headers={"X-SSA-Service-Token": settings.service_token},
            )
    except httpx.HTTPError as exc:
        raise WorkforceUnavailable("workforce 服务不可用") from exc
    if resp.status_code >= 400:
        raise WorkforceUnavailable(
            "workforce 快照返回异常", details={"status": resp.status_code}
        )
    data = resp.json()
    if not data.get("employees"):
        raise ValidationError("团队没有可排班员工", details={"team_id": team_id})
    return data


async def fetch_auto_schedule_teams() -> list[dict]:
    """Fetch teams that enabled automatic scheduling, with their latest published period."""
    settings = get_settings()
    if not settings.workforce_url:
        raise WorkforceUnavailable(
            "workforce 服务未配置", details={"code": "workforce_not_configured"}
        )
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(
                f"{settings.workforce_url}/internal/teams/auto-schedule",
                headers={"X-SSA-Service-Token": settings.service_token},
            )
    except httpx.HTTPError as exc:
        raise WorkforceUnavailable("workforce 服务不可用") from exc
    if resp.status_code >= 400:
        raise WorkforceUnavailable(
            "workforce 自动排班配置返回异常", details={"status": resp.status_code}
        )
    return resp.json().get("items") or []


async def assert_team_access(team_id: str, cookie: str) -> None:
    """Verify the caller is an admin or a manager of this team via the workforce profile."""
    settings = get_settings()
    if not settings.workforce_url:
        raise WorkforceUnavailable(
            "workforce 服务未配置", details={"code": "workforce_not_configured"}
        )
    try:
        async with httpx.AsyncClient(
            timeout=5.0, cookies={"ssa_session": cookie}
        ) as client:
            resp = await client.get(f"{settings.workforce_url}/workforce/api/me/profile")
    except httpx.HTTPError as exc:
        raise WorkforceUnavailable("workforce 服务不可用") from exc
    if resp.status_code == 401:
        raise HTTPException(status_code=401, detail="not authenticated")
    if resp.status_code >= 400:
        raise WorkforceUnavailable(
            "workforce 身份校验失败", details={"status": resp.status_code}
        )
    data = resp.json()
    if data.get("role") == "admin":
        return
    # 普通员工的 profile.teams 也包含本人团队，绝不能据此放行；只认 manager。
    if data.get("role") == "manager" and any(
        team.get("id") == team_id for team in data.get("teams") or []
    ):
        return
    raise NotFoundError("团队不存在或无权访问", details={"team_id": team_id})


def result_hash(session_id: str, solution: dict) -> str:
    raw = json.dumps({"session_id": session_id, "solution": solution}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()


async def publish_publication(payload: dict) -> dict:
    settings = get_settings()
    if not settings.workforce_url:
        raise WorkforceUnavailable(
            "workforce 服务未配置", details={"code": "workforce_not_configured"}
        )
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                f"{settings.workforce_url}/internal/publications",
                json=payload,
                headers={"X-SSA-Service-Token": settings.service_token},
            )
    except httpx.HTTPError as exc:
        raise WorkforceUnavailable("workforce 服务不可用") from exc
    if resp.status_code >= 400:
        raise WorkforcePublishFailed(
            "workforce 发布失败",
            details={"code": "workforce_publish_failed", "status": resp.status_code},
        )
    return resp.json()
