import hmac
import logging
from datetime import date, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from workforce.config import get_workforce_settings
from workforce.db import get_session
from workforce.models import Availability, Employee, Publication, Team

router = APIRouter(prefix="/internal", tags=["workforce-internal"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
logger = logging.getLogger(__name__)


async def require_service_token(
    token: Annotated[str, Header(alias="X-SSA-Service-Token")] = "",
) -> None:
    expected = get_workforce_settings().service_token
    if not expected:
        raise HTTPException(status_code=503, detail="service_token_not_configured")
    if not hmac.compare_digest(token.encode("utf-8"), expected.encode("utf-8")):
        raise HTTPException(status_code=401, detail="service_token_invalid")


@router.get("/snapshot", dependencies=[Depends(require_service_token)])
async def snapshot(
    team_id: str,
    start: date,
    session: SessionDep,
    days: int = Query(default=7, ge=1, le=56),
) -> dict:
    """Serve the scheduling roster snapshot: employees plus absence/preference dates."""
    team = await session.get(Team, team_id)
    if team is not None and not team.active:
        # 停用团队不参与排班：返回空名单，由 orchestrator 以 422 显式暴露。
        logger.warning("snapshot requested for inactive team team_id=%s", team_id)
        return {"team_id": team_id, "employees": []}
    end = start + timedelta(days=days - 1)
    employees = (
        await session.scalars(
            select(Employee)
            .where(Employee.team_id == team_id, Employee.active.is_(True))
            .order_by(Employee.employee_no)
        )
    ).all()
    items = []
    ignored_time_windowed = 0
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
            # Phase 1 只支持整日不可用/偏好；带时间窗的行忽略并显式告警，不静默丢弃。
            if row.start_time is not None:
                ignored_time_windowed += 1
                continue
            current = max(row.start_date, start)
            last = min(row.end_date, end)
            while current <= last:
                if row.kind == "unavailable":
                    unavailable.append(current.isoformat())
                elif row.kind == "preferred":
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
    if ignored_time_windowed:
        logger.warning("ignoring time-windowed availability rows count=%s", ignored_time_windowed)
    return {"team_id": team_id, "employees": items}


@router.get("/teams/auto-schedule", dependencies=[Depends(require_service_token)])
async def auto_schedule_teams(session: SessionDep) -> dict:
    """自动排班扫描输入：已启用团队 + 最近一期已发布班表（复用其班次与约束）。"""
    teams = (
        await session.scalars(
            select(Team).where(Team.active.is_(True), Team.auto_schedule_enabled.is_(True))
            .order_by(Team.name)
        )
    ).all()
    items = []
    for team in teams:
        publication = await session.scalar(
            select(Publication)
            .where(Publication.team_id == team.id, Publication.status == "published")
            .order_by(Publication.period_start.desc(), Publication.version.desc())
            .limit(1)
        )
        items.append(
            {
                "team_id": team.id,
                "name": team.name,
                "schedule_lead_days": team.schedule_lead_days,
                "last_publication": None
                if publication is None
                else {
                    "period_start": publication.period_start.isoformat(),
                    "days": publication.days,
                    "problem": (publication.payload or {}).get("problem") or {},
                },
            }
        )
    return {"items": items}
