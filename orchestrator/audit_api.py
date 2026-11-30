from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from common.db import get_session
from common.models import User
from orchestrator.audit import AuditDashboardRepo
from orchestrator.auth import require_admin

router = APIRouter(prefix="/v1/audit", tags=["audit"])
AdminDep = Annotated[User, Depends(require_admin)]
SessionDep = Annotated[AsyncSession, Depends(get_session)]


@router.get("/overview")
async def overview(
    session: SessionDep,
    _admin: AdminDep,
    limit: int = Query(default=20, ge=1, le=100),
) -> dict:
    return await AuditDashboardRepo(session).overview(limit)