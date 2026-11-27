from dataclasses import dataclass
from typing import Annotated

import httpx
from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from workforce.config import get_workforce_settings
from workforce.models import Employee, TeamManager


@dataclass(frozen=True)
class Identity:
    user_id: str
    username: str
    is_admin: bool


async def get_identity(request: Request) -> Identity:
    token = request.cookies.get("ssa_session")
    if not token:
        raise HTTPException(status_code=401, detail="not authenticated")
    settings = get_workforce_settings()
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(
                f"{settings.orchestrator_url}/v1/auth/me",
                cookies={"ssa_session": token},
            )
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=503, detail="auth_unavailable") from exc
    if resp.status_code == 401:
        raise HTTPException(status_code=401, detail="not authenticated")
    if resp.status_code >= 400:
        raise HTTPException(status_code=502, detail="auth_upstream_error")
    data = resp.json()
    return Identity(
        user_id=str(data["id"]),
        username=str(data["username"]),
        is_admin=bool(data.get("is_admin")),
    )


async def require_admin(identity: Annotated[Identity, Depends(get_identity)]) -> Identity:
    if not identity.is_admin:
        raise HTTPException(status_code=404, detail="not_found")
    return identity


async def require_team_manager(
    session: AsyncSession, identity: Identity, team_id: str
) -> None:
    if identity.is_admin:
        return
    row = await session.get(TeamManager, {"team_id": team_id, "user_id": identity.user_id})
    if row is None:
        raise HTTPException(status_code=404, detail="not_found")


async def employee_for_user(session: AsyncSession, user_id: str) -> Employee | None:
    return await session.scalar(select(Employee).where(Employee.user_id == user_id))
