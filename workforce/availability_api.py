from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from common.ids import new_id
from workforce.auth import Identity, get_identity, require_team_manager
from workforce.db import get_session
from workforce.models import Availability, Employee

router = APIRouter(prefix="/workforce/api/availability", tags=["workforce-availability"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
IdentityDep = Annotated[Identity, Depends(get_identity)]


def _valid_time(value: str | None) -> str | None:
    if value is None:
        return None
    parts = value.split(":")
    if len(parts) != 2 or not all(p.isdigit() for p in parts):
        raise ValueError("时间必须为 HH:MM")
    hour, minute = int(parts[0]), int(parts[1])
    if hour > 23 or minute > 59 or minute % 30 != 0:
        raise ValueError("时间必须对齐 30 分钟网格")
    return f"{hour:02d}:{minute:02d}"


class AvailabilityIn(BaseModel):
    employee_id: str
    start_date: date
    end_date: date
    start_time: str | None = None
    end_time: str | None = None
    kind: str = Field(default="unavailable", pattern="^(unavailable|preferred)$")
    note: str = Field(default="", max_length=300)

    @model_validator(mode="after")
    def _check(self) -> "AvailabilityIn":
        if self.end_date < self.start_date:
            raise ValueError("结束日期不能早于开始日期")
        self.start_time = _valid_time(self.start_time)
        self.end_time = _valid_time(self.end_time)
        if (self.start_time is None) != (self.end_time is None):
            raise ValueError("开始与结束时间必须同时提供")
        if self.start_time and self.end_time and self.start_time >= self.end_time:
            raise ValueError("开始时间必须早于结束时间")
        return self


def _payload(row: Availability) -> dict:
    return {
        "id": row.id,
        "employee_id": row.employee_id,
        "start_date": row.start_date.isoformat(),
        "end_date": row.end_date.isoformat(),
        "start_time": row.start_time,
        "end_time": row.end_time,
        "kind": row.kind,
        "note": row.note,
        "status": row.status,
    }


async def _authorize(session: AsyncSession, identity: Identity, employee_id: str) -> Employee:
    row = await session.get(Employee, employee_id)
    if row is None:
        raise HTTPException(status_code=404, detail="not_found")
    if identity.is_admin:
        return row
    if row.user_id == identity.user_id:
        return row
    await require_team_manager(session, identity, row.team_id)
    return row


@router.get("")
async def list_availability(
    employee_id: str,
    start: date,
    end: date,
    session: SessionDep,
    identity: IdentityDep,
) -> dict:
    await _authorize(session, identity, employee_id)
    rows = (
        await session.scalars(
            select(Availability)
            .where(
                Availability.employee_id == employee_id,
                Availability.start_date <= end,
                Availability.end_date >= start,
                Availability.status == "active",
            )
            .order_by(Availability.start_date)
        )
    ).all()
    return {"items": [_payload(row) for row in rows]}


@router.post("", status_code=201)
async def create_availability(
    body: AvailabilityIn, session: SessionDep, identity: IdentityDep
) -> dict:
    await _authorize(session, identity, body.employee_id)
    if body.start_time is None:
        overlap = await session.scalar(
            select(Availability).where(
                Availability.employee_id == body.employee_id,
                Availability.start_date <= body.end_date,
                Availability.end_date >= body.start_date,
                Availability.start_time.is_(None),
                Availability.status == "active",
            )
        )
        if overlap is not None:
            raise HTTPException(status_code=409, detail="availability_overlap")
    row = Availability(
        id=new_id("av_"),
        employee_id=body.employee_id,
        start_date=body.start_date,
        end_date=body.end_date,
        start_time=body.start_time,
        end_time=body.end_time,
        kind=body.kind,
        note=body.note,
        created_by=identity.user_id,
    )
    session.add(row)
    await session.commit()
    return _payload(row)


@router.post("/{availability_id}/cancel")
async def cancel_availability(
    availability_id: str, session: SessionDep, identity: IdentityDep
) -> dict:
    row = await session.get(Availability, availability_id)
    if row is None:
        raise HTTPException(status_code=404, detail="not_found")
    await _authorize(session, identity, row.employee_id)
    row.status = "cancelled"
    await session.commit()
    return _payload(row)
