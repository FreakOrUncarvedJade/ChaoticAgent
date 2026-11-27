from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from workforce.auth import Identity, get_identity
from workforce.db import get_session
from workforce.models import Assignment, Confirmation, Employee, Publication, Team, TeamManager

router = APIRouter(prefix="/workforce/api/me", tags=["workforce-me"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
IdentityDep = Annotated[Identity, Depends(get_identity)]


@router.get("/profile")
async def my_profile(session: SessionDep, identity: IdentityDep) -> dict:
    employee = await session.scalar(select(Employee).where(Employee.user_id == identity.user_id))
    if identity.is_admin:
        role = "admin"
        teams = (
            await session.scalars(
                select(Team).where(Team.active.is_(True)).order_by(Team.name)
            )
        ).all()
    else:
        managed_ids = (
            await session.scalars(
                select(TeamManager.team_id).where(TeamManager.user_id == identity.user_id)
            )
        ).all()
        if managed_ids:
            role = "manager"
            teams = (
                await session.scalars(
                    select(Team)
                    .where(Team.id.in_(managed_ids), Team.active.is_(True))
                    .order_by(Team.name)
                )
            ).all()
        else:
            role = "employee"
            teams = (
                [await session.get(Team, employee.team_id)] if employee is not None else []
            )
            teams = [team for team in teams if team is not None and team.active]
    return {
        "role": role,
        "teams": [{"id": team.id, "name": team.name} for team in teams],
        "employee_id": employee.id if employee is not None else None,
    }


@router.get("/schedule")
async def my_schedule(session: SessionDep, identity: IdentityDep) -> dict:
    employee = await session.scalar(select(Employee).where(Employee.user_id == identity.user_id))
    if employee is None:
        raise HTTPException(status_code=404, detail="not_found")
    publication = await session.scalar(
        select(Publication)
        .where(Publication.team_id == employee.team_id, Publication.status == "published")
        .order_by(Publication.published_at.desc())
        .limit(1)
    )
    if publication is None:
        return {"publication": None, "assignments": [], "confirmation": None}
    assignments = (
        await session.scalars(
            select(Assignment).where(
                Assignment.publication_id == publication.id,
                Assignment.employee_id == employee.id,
            ).order_by(Assignment.date, Assignment.start_time)
        )
    ).all()
    confirmation = await session.get(
        Confirmation, {"publication_id": publication.id, "employee_id": employee.id}
    )
    return {
        "publication": {
            "id": publication.id,
            "version": publication.version,
            "period_start": publication.period_start.isoformat(),
            "days": publication.days,
        },
        "assignments": [
            {
                "id": row.id,
                "date": row.date.isoformat(),
                "shift_id": row.shift_id,
                "start_time": row.start_time,
                "end_time": row.end_time,
            }
            for row in assignments
        ],
        "confirmation": None
        if confirmation is None
        else {"status": confirmation.status, "reason": confirmation.reason},
    }
