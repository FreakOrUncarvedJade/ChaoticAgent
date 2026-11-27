from datetime import date, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from workforce.config import get_workforce_settings
from workforce.db import get_session
from workforce.models import Availability, Employee

router = APIRouter(prefix="/internal", tags=["workforce-internal"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]


async def require_service_token(
    token: Annotated[str, Header(alias="X-SSA-Service-Token")] = "",
) -> None:
    expected = get_workforce_settings().service_token
    if not expected:
        raise HTTPException(status_code=503, detail="service_token_not_configured")
    if token != expected:
        raise HTTPException(status_code=401, detail="service_token_invalid")


@router.get("/snapshot", dependencies=[Depends(require_service_token)])
async def snapshot(
    team_id: str,
    start: date,
    session: SessionDep,
    days: int = Query(default=7, ge=1, le=56),
) -> dict:
    """Serve the scheduling roster snapshot: employees plus absence/preference dates."""
    end = start + timedelta(days=days - 1)
    employees = (
        await session.scalars(
            select(Employee)
            .where(Employee.team_id == team_id, Employee.active.is_(True))
            .order_by(Employee.employee_no)
        )
    ).all()
    items = []
    for employee in employees:
        rows = (
            await session.scalars(
                select(Availability).where(
                    Availability.employee_id == employee.id,
                    Availability.status == "active",
                    Availability.start_date <= end,
                    Availability.end_date >= start,
                )
            )
        ).all()
        unavailable: list[str] = []
        wanted_dates: list[str] = []
        for row in rows:
            current = row.start_date
            while current <= row.end_date:
                if row.kind == "unavailable" and row.start_time is None:
                    unavailable.append(current.isoformat())
                elif row.kind == "preferred" and row.start_time is None:
                    wanted_dates.append(current.isoformat())
                current += timedelta(days=1)
        items.append(
            {
                "id": employee.id,
                "skills": employee.skills,
                "attributes": employee.attributes,
                "hourly_cost": employee.hourly_cost,
                "max_weekly_hours": employee.max_weekly_hours,
                "unavailable": sorted(set(unavailable)),
                "preferences": {"wanted_dates": sorted(set(wanted_dates))},
            }
        )
    return {"team_id": team_id, "employees": items}
