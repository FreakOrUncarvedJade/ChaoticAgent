from datetime import date

import httpx

from common.config import get_settings
from common.errors import UpstreamError, ValidationError


class WorkforceUnavailable(UpstreamError):
    code, http_status = "workforce_unavailable", 503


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
