import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from common.ids import new_id
from workforce import analytics
from workforce.audit import record_audit
from workforce.auth import Identity, get_identity, require_team_manager
from workforce.db import get_session
from workforce.models import (
    Assignment,
    Confirmation,
    Employee,
    LeaveRequest,
    Notification,
    Publication,
    SwapRequest,
    Team,
    TeamManager,
)

router = APIRouter(prefix="/workforce/api", tags=["workforce-operations"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
IdentityDep = Annotated[Identity, Depends(get_identity)]

logger = logging.getLogger(__name__)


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

    team_ids = [team.id for team in teams]
    latest: dict[str, Publication] = {}
    if team_ids:
        publications = (
            await session.scalars(
                select(Publication).where(
                    Publication.team_id.in_(team_ids),
                    Publication.status == "published",
                )
            )
        ).all()
        for publication in publications:
            current = latest.get(publication.team_id)
            if current is None or (
                publication.published_at,
                publication.version,
            ) > (
                current.published_at,
                current.version,
            ):
                latest[publication.team_id] = publication

    counts_by_publication: dict[str, dict[str, int]] = {}
    publication_ids = [publication.id for publication in latest.values()]
    if publication_ids:
        rows = (
            await session.execute(
                select(Confirmation.publication_id, Confirmation.status, func.count())
                .where(Confirmation.publication_id.in_(publication_ids))
                .group_by(Confirmation.publication_id, Confirmation.status)
            )
        ).all()
        for publication_id, status, count in rows:
            if status not in ("pending", "confirmed", "declined"):
                continue
            bucket = counts_by_publication.setdefault(
                publication_id,
                {"pending": 0, "confirmed": 0, "declined": 0, "total": 0},
            )
            bucket[status] = int(count)
            bucket["total"] += int(count)

    costs: dict[str, dict] = {}
    if publication_ids:
        assignment_rows = (
            await session.scalars(
                select(Assignment).where(Assignment.publication_id.in_(publication_ids))
            )
        ).all()
        grouped: dict[str, list[Assignment]] = {}
        for row in assignment_rows:
            grouped.setdefault(row.publication_id, []).append(row)
        employees = await analytics.employees_by_id(
            session, {row.employee_id for row in assignment_rows}
        )
        try:
            for publication in latest.values():
                costs[publication.id] = analytics.cost_totals(
                    grouped.get(publication.id, []), employees
                )
        except analytics.InvalidShiftTime as exc:
            logger.error("operations summary hit an invalid assignment time: %s", exc)
            raise HTTPException(status_code=500, detail="invalid_shift_time") from exc

    leave_counts: dict[str, int] = {}
    if team_ids:
        rows = (
            await session.execute(
                select(LeaveRequest.team_id, func.count())
                .where(
                    LeaveRequest.team_id.in_(team_ids),
                    LeaveRequest.status == "pending",
                )
                .group_by(LeaveRequest.team_id)
            )
        ).all()
        leave_counts = {team_id: int(count) for team_id, count in rows}

    swap_counts: dict[str, int] = {}
    if team_ids:
        rows = (
            await session.execute(
                select(SwapRequest.team_id, func.count())
                .where(
                    SwapRequest.team_id.in_(team_ids),
                    # Only manager approval is a manager task; pending_target is the
                    # colleague's action and must not inflate this count.
                    SwapRequest.status == "pending_manager",
                )
                .group_by(SwapRequest.team_id)
            )
        ).all()
        swap_counts = {team_id: int(count) for team_id, count in rows}

    items: list[dict] = []
    for team in teams:
        publication = latest.get(team.id)
        counts = {"pending": 0, "confirmed": 0, "declined": 0, "total": 0}
        if publication is not None:
            counts.update(counts_by_publication.get(publication.id, {}))
        items.append(
            {
                "team_id": team.id,
                "team_name": team.name,
                "publication": _publication_payload(publication),
                "counts": counts,
                "cost": costs.get(publication.id) if publication is not None else None,
                "pending_leaves": leave_counts.get(team.id, 0),
                "pending_swaps": swap_counts.get(team.id, 0),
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


def _csv_cell(value: str) -> str:
    text = value.replace("\r\n", "\n").replace("\r", "\n")
    if any(ch in text for ch in [",", '"', "\n"]):
        return '"' + text.replace('"', '""') + '"'
    return text


@router.get("/publications/{publication_id}/export.csv")
async def export_csv(
    publication_id: str, session: SessionDep, identity: IdentityDep
) -> Response:
    publication = await session.get(Publication, publication_id)
    if publication is None:
        raise HTTPException(status_code=404, detail="not_found")
    await require_team_manager(session, identity, publication.team_id)

    assignments = (
        await session.scalars(
            select(Assignment).where(Assignment.publication_id == publication_id)
        )
    ).all()
    employees = {
        row.id: row
        for row in (
            await session.scalars(
                select(Employee).where(
                    Employee.id.in_({item.employee_id for item in assignments})
                )
            )
        ).all()
    }
    assignments = sorted(
        assignments,
        key=lambda item: (
            item.date,
            employees[item.employee_id].employee_no if item.employee_id in employees else "",
        ),
    )
    confirmations = {
        row.employee_id: row
        for row in (
            await session.scalars(
                select(Confirmation).where(Confirmation.publication_id == publication_id)
            )
        ).all()
    }
    status_labels = {"pending": "待确认", "confirmed": "已确认", "declined": "已拒绝"}
    header = "员工工号,员工姓名,日期,班次,开始时间,结束时间,确认状态,拒绝原因"
    lines = [header]
    for item in assignments:
        employee = employees.get(item.employee_id)
        confirmation = confirmations.get(item.employee_id)
        lines.append(
            ",".join(
                _csv_cell(value)
                for value in [
                    employee.employee_no if employee else "",
                    employee.display_name if employee else "",
                    item.date.isoformat(),
                    item.shift_id,
                    item.start_time,
                    item.end_time,
                    status_labels.get(confirmation.status, "")
                    if confirmation
                    else "待确认",
                    confirmation.reason if confirmation else "",
                ]
            )
        )
    content = "\ufeff" + "\r\n".join(lines) + "\r\n"
    return Response(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="schedule-{publication_id}.csv"'
        },
    )
