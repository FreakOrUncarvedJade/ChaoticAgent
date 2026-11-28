import logging
import secrets
from datetime import UTC, date, datetime, timedelta
from typing import Annotated
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from workforce.audit import record_audit
from workforce.auth import Identity, employee_for_user, get_identity, require_team_manager
from workforce.db import get_session
from workforce.ics import build_calendar
from workforce.models import Assignment, CalendarToken, Employee, Publication, Team

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/workforce/api", tags=["workforce-calendar"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
IdentityDep = Annotated[Identity, Depends(get_identity)]


def _url(token: str) -> str:
    return f"/workforce-api/calendar/{token}.ics"


async def _find_token(session: AsyncSession, employee_id: str) -> CalendarToken | None:
    return await session.get(CalendarToken, employee_id)


async def _token_for(session: AsyncSession, employee_id: str) -> CalendarToken:
    row = await _find_token(session, employee_id)
    if row is None:
        row = CalendarToken(employee_id=employee_id, token=secrets.token_urlsafe(32))
        session.add(row)
    return row


@router.get("/me/calendar")
async def my_calendar(session: SessionDep, identity: IdentityDep) -> dict:
    employee = await employee_for_user(session, identity.user_id)
    if employee is None:
        raise HTTPException(status_code=404, detail="not_found")
    employee_id = employee.id
    row = await _token_for(session, employee_id)
    try:
        await session.commit()
    except IntegrityError:
        # A concurrent first request inserted the same row; reuse its token.
        await session.rollback()
        existing = await _find_token(session, employee_id)
        if existing is None:
            raise
        return {"url": _url(existing.token)}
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


@router.get("/calendar/{token}.ics")
async def calendar_feed(token: str, session: SessionDep) -> Response:
    row = await session.scalar(
        select(CalendarToken).where(CalendarToken.token == token)
    )
    if row is None:
        raise HTTPException(status_code=404, detail="not_found")
    employee = await session.get(Employee, row.employee_id)
    if employee is None:
        raise HTTPException(status_code=404, detail="not_found")
    team = await session.get(Team, employee.team_id)
    if team is None:
        raise HTTPException(status_code=404, detail="not_found")
    try:
        tz = ZoneInfo(team.timezone)
        today = datetime.now(UTC).astimezone(tz).date()
    except ZoneInfoNotFoundError:
        logger.error("invalid team timezone team_id=%s timezone=%s", team.id, team.timezone)
        raise HTTPException(status_code=500, detail="invalid_timezone") from None
    publications = (
        await session.scalars(
            select(Publication)
            .where(
                Publication.team_id == team.id,
                Publication.status == "published",
            )
            .order_by(Publication.published_at.desc(), Publication.version.desc())
        )
    ).all()
    upcoming = [
        publication
        for publication in publications
        if publication.period_start + timedelta(days=publication.days - 1) >= today
    ]
    assignments: list[Assignment] = []
    if upcoming:
        rows = (
            await session.scalars(
                select(Assignment).where(
                    Assignment.publication_id.in_(
                        [publication.id for publication in upcoming]
                    ),
                    Assignment.employee_id == employee.id,
                )
            )
        ).all()
        rank = {publication.id: index for index, publication in enumerate(upcoming)}
        by_date: dict[date, Assignment] = {}
        for assignment in sorted(
            rows,
            key=lambda item: (rank[item.publication_id], item.date, item.start_time),
        ):
            by_date.setdefault(assignment.date, assignment)
        assignments = sorted(
            by_date.values(), key=lambda item: (item.date, item.start_time)
        )
    body = build_calendar(
        team_name=team.name,
        timezone=team.timezone,
        events=[
            {
                "employee_id": item.employee_id,
                "date": item.date,
                "shift_id": item.shift_id,
                "start_time": item.start_time,
                "end_time": item.end_time,
            }
            for item in assignments
        ],
    )
    return Response(
        content=body,
        media_type="text/calendar; charset=utf-8",
        headers={"Cache-Control": "no-cache"},
    )
