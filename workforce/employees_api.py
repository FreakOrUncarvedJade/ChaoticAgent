from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from common.ids import new_id
from workforce.audit import record_audit
from workforce.auth import Identity, get_identity, require_team_manager
from workforce.clients import create_user
from workforce.db import get_session
from workforce.models import Employee, Team

router = APIRouter(prefix="/workforce/api/employees", tags=["workforce-employees"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
IdentityDep = Annotated[Identity, Depends(get_identity)]


class EmployeeIn(BaseModel):
    team_id: str
    employee_no: str = Field(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9_.-]+$")
    display_name: str = Field(min_length=1, max_length=80)
    skills: list[str] = Field(default_factory=list)
    attributes: dict[str, str] = Field(default_factory=dict)
    hourly_cost: float = Field(default=0.0, ge=0)
    max_weekly_hours: float = Field(default=40.0, ge=0, le=1344)


class EmployeePatch(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=80)
    skills: list[str] | None = None
    attributes: dict[str, str] | None = None
    hourly_cost: float | None = Field(default=None, ge=0)
    max_weekly_hours: float | None = Field(default=None, ge=0, le=1344)
    active: bool | None = None

    @model_validator(mode="after")
    def _reject_null(self) -> "EmployeePatch":
        for field in self.model_fields_set:
            if getattr(self, field) is None:
                raise ValueError(f"{field} 不能为空")
        return self


def _payload(row: Employee) -> dict:
    return {
        "id": row.id,
        "user_id": row.user_id,
        "team_id": row.team_id,
        "employee_no": row.employee_no,
        "display_name": row.display_name,
        "skills": row.skills,
        "attributes": row.attributes,
        "hourly_cost": row.hourly_cost,
        "max_weekly_hours": row.max_weekly_hours,
        "active": row.active,
    }


@router.get("")
async def list_employees(
    team_id: str, session: SessionDep, identity: IdentityDep
) -> dict:
    await require_team_manager(session, identity, team_id)
    rows = (
        await session.scalars(
            select(Employee).where(Employee.team_id == team_id).order_by(Employee.employee_no)
        )
    ).all()
    return {"items": [_payload(row) for row in rows]}


@router.post("", status_code=201)
async def create_employee(
    body: EmployeeIn, session: SessionDep, identity: IdentityDep
) -> dict:
    await require_team_manager(session, identity, body.team_id)
    if await session.get(Team, body.team_id) is None:
        raise HTTPException(status_code=404, detail="not_found")
    row = Employee(
        id=new_id("emp_"),
        team_id=body.team_id,
        employee_no=body.employee_no,
        display_name=body.display_name,
        skills=body.skills,
        attributes=body.attributes,
        hourly_cost=body.hourly_cost,
        max_weekly_hours=body.max_weekly_hours,
    )
    session.add(row)
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail="employee_no_exists") from exc
    return _payload(row)


@router.patch("/{employee_id}")
async def update_employee(
    employee_id: str, body: EmployeePatch, session: SessionDep, identity: IdentityDep
) -> dict:
    row = await session.get(Employee, employee_id)
    if row is None:
        raise HTTPException(status_code=404, detail="not_found")
    await require_team_manager(session, identity, row.team_id)
    for key, value in body.model_dump(exclude_unset=True).items():
        setattr(row, key, value)
    await session.commit()
    return _payload(row)


@router.post("/{employee_id}/invite")
async def invite_employee(
    employee_id: str, session: SessionDep, identity: IdentityDep
) -> dict:
    row = await session.get(Employee, employee_id)
    if row is None:
        raise HTTPException(status_code=404, detail="not_found")
    await require_team_manager(session, identity, row.team_id)
    if row.user_id:
        raise HTTPException(status_code=409, detail="account_exists")
    account = await create_user(row.employee_no)
    row.user_id = account["user_id"]
    record_audit(
        session,
        actor_user_id=identity.user_id,
        action="employee.invite",
        entity="employee",
        entity_id=row.id,
        detail={
            "team_id": row.team_id,
            "user_id": account["user_id"],
            "username": account["username"],
        },
    )
    await session.commit()
    return {
        "user_id": account["user_id"],
        "username": account["username"],
        "temporary_password": account["temporary_password"],
    }
