from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from common.ids import new_id
from workforce.audit import record_audit
from workforce.auth import Identity, get_identity, require_team_manager
from workforce.db import get_session
from workforce.models import Confirmation, Employee, Notification, Publication, Team, TeamManager

router = APIRouter(prefix="/workforce/api", tags=["workforce-operations"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
IdentityDep = Annotated[Identity, Depends(get_identity)]


def _publication_payload(row: Publication | None) -> dict | None:
    if row is None:
        return None
    return {
        "id": row.id,
        "version": row.version,
        "period_start": row.period_start.isoformat(),
        "days": row.days,
        "status": row.status,
        "published_at": row.published_at.isoformat() if row.published_at else None,
    }


@router.get("/operations/summary")
async def operations_summary(session: SessionDep, identity: IdentityDep) -> dict:
    if identity.is_admin:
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
        if not managed_ids:
            raise HTTPException(status_code=403, detail="forbidden")
        teams = (
            await session.scalars(
                select(Team)
                .where(Team.id.in_(managed_ids), Team.active.is_(True))
                .order_by(Team.name)
            )
        ).all()

    items: list[dict] = []
    for team in teams:
        publication = await session.scalar(
            select(Publication)
            .where(Publication.team_id == team.id, Publication.status == "published")
            .order_by(Publication.published_at.desc(), Publication.version.desc())
            .limit(1)
        )
        counts = {"pending": 0, "confirmed": 0, "declined": 0, "total": 0}
        if publication is not None:
            rows = (
                await session.execute(
                    select(Confirmation.status, func.count())
                    .where(Confirmation.publication_id == publication.id)
                    .group_by(Confirmation.status)
                )
            ).all()
            total = 0
            for status, count in rows:
                if status in counts:
                    counts[status] = int(count)
                    total += int(count)
            counts["total"] = total
        items.append(
            {
                "team_id": team.id,
                "team_name": team.name,
                "publication": _publication_payload(publication),
                "counts": counts,
            }
        )

    items.sort(
        key=lambda item: (
            -(item["counts"]["pending"] + item["counts"]["declined"]),
            item["team_name"],
        )
    )
    return {"items": items}


class ReminderIn(BaseModel):
    employee_ids: list[str] | None = Field(default=None, max_length=500)


@router.post("/publications/{publication_id}/reminders")
async def remind_pending(
    publication_id: str,
    body: ReminderIn,
    session: SessionDep,
    identity: IdentityDep,
) -> dict:
    publication = await session.get(Publication, publication_id)
    if publication is None:
        raise HTTPException(status_code=404, detail="not_found")
    await require_team_manager(session, identity, publication.team_id)
    if publication.status != "published":
        raise HTTPException(status_code=409, detail="publication_superseded")

    pending = (
        await session.scalars(
            select(Confirmation).where(
                Confirmation.publication_id == publication_id,
                Confirmation.status == "pending",
            )
        )
    ).all()
    target_ids = {row.employee_id for row in pending}
    if body.employee_ids is not None:
        target_ids &= set(body.employee_ids)

    employees = (
        {
            row.id: row
            for row in (
                await session.scalars(
                    select(Employee).where(
                        Employee.id.in_(target_ids),
                        Employee.team_id == publication.team_id,
                    )
                )
            ).all()
        }
        if target_ids
        else {}
    )
    reminded = 0
    skipped_no_account = 0
    for employee_id in sorted(target_ids):
        employee = employees.get(employee_id)
        if employee is None:
            continue
        if not employee.user_id:
            skipped_no_account += 1
            continue
        session.add(
            Notification(
                id=new_id("ntf_"),
                user_id=employee.user_id,
                type="reminder",
                title="请确认班表",
                body=(
                    f"{publication.period_start.isoformat()} 起 {publication.days} 天"
                    "班表尚未确认，请尽快确认。"
                ),
                link="/me",
            )
        )
        reminded += 1

    team = await session.get(Team, publication.team_id)
    team_name = team.name if team is not None else publication.team_id
    message = (
        f"【班表提醒】{team_name} {publication.period_start.isoformat()} 起 "
        f"{publication.days} 天班表尚未确认，请尽快在「我的班表」确认。"
    )
    record_audit(
        session,
        actor_user_id=identity.user_id,
        action="publication.remind",
        entity="publication",
        entity_id=publication_id,
        detail={
            "publication_id": publication_id,
            "team_id": publication.team_id,
            "reminded": reminded,
            "skipped_no_account": skipped_no_account,
        },
    )
    await session.commit()
    return {
        "reminded": reminded,
        "skipped_no_account": skipped_no_account,
        "message": message,
    }
