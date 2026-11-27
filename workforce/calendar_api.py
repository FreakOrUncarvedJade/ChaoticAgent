import secrets
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from workforce.audit import record_audit
from workforce.auth import Identity, employee_for_user, get_identity, require_team_manager
from workforce.db import get_session
from workforce.models import CalendarToken, Employee

router = APIRouter(prefix="/workforce/api", tags=["workforce-calendar"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
IdentityDep = Annotated[Identity, Depends(get_identity)]


def _url(token: str) -> str:
    return f"/workforce-api/calendar/{token}.ics"


async def _token_for(session: AsyncSession, employee_id: str) -> CalendarToken:
    row = await session.get(CalendarToken, employee_id)
    if row is None:
        row = CalendarToken(employee_id=employee_id, token=secrets.token_urlsafe(32))
        session.add(row)
    return row


@router.get("/me/calendar")
async def my_calendar(session: SessionDep, identity: IdentityDep) -> dict:
    employee = await employee_for_user(session, identity.user_id)
    if employee is None:
        raise HTTPException(status_code=404, detail="not_found")
    row = await _token_for(session, employee.id)
    await session.commit()
    return {"url": _url(row.token)}


@router.post("/employees/{employee_id}/calendar-token/reset")
async def reset_calendar(
    employee_id: str, session: SessionDep, identity: IdentityDep
) -> dict:
    employee = await session.get(Employee, employee_id)
    if employee is None:
        raise HTTPException(status_code=404, detail="not_found")
    await require_team_manager(session, identity, employee.team_id)
    row = await session.get(CalendarToken, employee_id)
    token = secrets.token_urlsafe(32)
    if row is None:
        session.add(CalendarToken(employee_id=employee_id, token=token))
    else:
        row.token = token
    record_audit(
        session,
        actor_user_id=identity.user_id,
        action="employee.calendar_reset",
        entity="employee",
        entity_id=employee_id,
        detail={"employee_id": employee_id, "team_id": employee.team_id},
    )
    await session.commit()
    return {"url": _url(token)}
