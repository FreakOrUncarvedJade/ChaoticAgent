from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from common.ids import new_id
from workforce.auth import Identity, get_identity, require_admin
from workforce.db import get_session
from workforce.models import Employee, Team, TeamManager

router = APIRouter(prefix="/workforce/api/teams", tags=["workforce-teams"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
AdminDep = Annotated[Identity, Depends(require_admin)]
IdentityDep = Annotated[Identity, Depends(get_identity)]


class TeamIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=300)
    timezone: str = Field(default="Asia/Shanghai", max_length=64)
    auto_schedule_enabled: bool = False
    schedule_lead_days: int = Field(default=3, ge=0, le=30)


class TeamPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=300)
    timezone: str | None = Field(default=None, max_length=64)
    active: bool | None = None
    auto_schedule_enabled: bool | None = None
    schedule_lead_days: int | None = Field(default=None, ge=0, le=30)

    @model_validator(mode="after")
    def _reject_null(self) -> "TeamPatch":
        for field in self.model_fields_set:
            if getattr(self, field) is None:
                raise ValueError(f"{field} 不能为空")
        return self


class ManagersIn(BaseModel):
    user_ids: list[str] = Field(default_factory=list, max_length=50)


def _team_payload(team: Team, managers: list[str], employee_count: int) -> dict:
    return {
        "id": team.id,
        "name": team.name,
        "description": team.description,
        "timezone": team.timezone,
        "active": team.active,
        "auto_schedule_enabled": team.auto_schedule_enabled,
        "schedule_lead_days": team.schedule_lead_days,
        "managers": managers,
        "employee_count": employee_count,
    }


async def _manager_ids(session: AsyncSession, team_id: str) -> list[str]:
    rows = await session.scalars(select(TeamManager.user_id).where(TeamManager.team_id == team_id))
    return list(rows)


@router.get("")
async def list_teams(session: SessionDep, identity: IdentityDep) -> dict:
    if identity.is_admin:
        teams = (await session.scalars(select(Team).order_by(Team.name))).all()
    else:
        team_ids = select(TeamManager.team_id).where(TeamManager.user_id == identity.user_id)
        teams = (
            await session.scalars(
                select(Team)
                .where(Team.id.in_(team_ids), Team.active.is_(True))
                .order_by(Team.name)
            )
        ).all()
    items = []
    for team in teams:
        count = await session.scalar(
            select(func.count()).select_from(Employee).where(Employee.team_id == team.id)
        )
        items.append(_team_payload(team, await _manager_ids(session, team.id), int(count or 0)))
    return {"items": items}


@router.post("", status_code=201)
async def create_team(body: TeamIn, session: SessionDep, _admin: AdminDep) -> dict:
    exists = await session.scalar(select(Team).where(Team.name == body.name))
    if exists is not None:
        raise HTTPException(status_code=409, detail="team_name_exists")
    team = Team(
        id=new_id("team_"),
        name=body.name,
        description=body.description,
        timezone=body.timezone,
        auto_schedule_enabled=body.auto_schedule_enabled,
        schedule_lead_days=body.schedule_lead_days,
    )
    session.add(team)
    await session.commit()
    return _team_payload(team, [], 0)


@router.patch("/{team_id}")
async def update_team(
    team_id: str, body: TeamPatch, session: SessionDep, _admin: AdminDep
) -> dict:
    team = await session.get(Team, team_id)
    if team is None:
        raise HTTPException(status_code=404, detail="not_found")
    data = body.model_dump(exclude_unset=True)
    if "name" in data and data["name"] != team.name:
        exists = await session.scalar(select(Team).where(Team.name == data["name"]))
        if exists is not None:
            raise HTTPException(status_code=409, detail="team_name_exists")
    for key, value in data.items():
        setattr(team, key, value)
    await session.commit()
    count = await session.scalar(
        select(func.count()).select_from(Employee).where(Employee.team_id == team.id)
    )
    return _team_payload(team, await _manager_ids(session, team.id), int(count or 0))


@router.put("/{team_id}/managers")
async def set_managers(
    team_id: str, body: ManagersIn, session: SessionDep, _admin: AdminDep
) -> dict:
    team = await session.get(Team, team_id)
    if team is None:
        raise HTTPException(status_code=404, detail="not_found")
    await session.execute(delete(TeamManager).where(TeamManager.team_id == team_id))
    for user_id in sorted(set(body.user_ids)):
        session.add(TeamManager(team_id=team_id, user_id=user_id))
    await session.commit()
    count = await session.scalar(
        select(func.count()).select_from(Employee).where(Employee.team_id == team.id)
    )
    return _team_payload(team, sorted(set(body.user_ids)), int(count or 0))
