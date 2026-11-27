import httpx
from fastapi import HTTPException

from workforce.config import get_workforce_settings


async def create_user(username: str) -> dict:
    settings = get_workforce_settings()
    if not settings.service_token:
        raise HTTPException(status_code=503, detail="service_token_not_configured")
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(
                f"{settings.orchestrator_url}/v1/internal/users",
                json={"username": username},
                headers={"X-SSA-Service-Token": settings.service_token},
            )
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=503, detail="orchestrator_unavailable") from exc
    if resp.status_code == 409:
        raise HTTPException(status_code=409, detail="username_exists")
    if resp.status_code >= 400:
        raise HTTPException(status_code=502, detail="orchestrator_upstream_error")
    return resp.json()
