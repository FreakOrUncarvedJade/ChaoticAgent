from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from common.ids import new_id
from workforce.auth import Identity, get_identity, require_team_manager
from workforce.db import get_session
from workforce.internal_api import require_service_token
from workforce.models import (
    Assignment,
    Confirmation,
    Employee,
    Notification,
    Publication,
    TeamManager,
    utcnow,
)

router = APIRouter(tags=["workforce-publications"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
IdentityDep = Annotated[Identity, Depends(get_identity)]


class PublishIn(BaseModel):
    team_id: str
    session_id: str
    period_start: date
    days: int = Field(ge=1, le=56)
    problem: dict
    solution: dict
    result_hash: str = Field(min_length=8, max_length=64)
    published_by: str = Field(default="")


class ConfirmationIn(BaseModel):
    action: str = Field(pattern="^(confirm|decline)$")
    reason: str = Field(default="", max_length=300)


def _payload(row: Publication) -> dict:
    return {
        "id": row.id,
        "team_id": row.team_id,
        "session_id": row.session_id,
        "version": row.version,
        "period_start": row.period_start.isoformat(),
        "days": row.days,
        "status": row.status,
        "published_at": row.published_at.isoformat() if row.published_at else None,
    }


@router.post(
    "/internal/publications",
    status_code=201,
    dependencies=[Depends(require_service_token)],
)
async def publish(body: PublishIn, session: SessionDep, response: Response) -> dict:
    existing = await session.scalar(
        select(Publication).where(Publication.result_hash == body.result_hash)
    )
    if existing is not None:
        response.status_code = 200
        return {"publication_id": existing.id, "version": existing.version}
    shifts = {
        str(shift["id"]): (str(shift["start"]), str(shift["end"]))
        for shift in body.problem.get("shifts", [])
    }
    version = int(
        await session.scalar(
            select(func.max(Publication.version)).where(
                Publication.team_id == body.team_id,
                Publication.period_start == body.period_start,
            )
        )
        or 0
    ) + 1
    previous = await session.scalar(
        select(Publication)
        .where(
            Publication.team_id == body.team_id,
            Publication.period_start == body.period_start,
            Publication.status == "published",
        )
        .order_by(Publication.version.desc())
        .limit(1)
    )
    previous_assignments: dict[str, list[tuple[str, str]]] = {}
    previous_confirmations: dict[str, str] = {}
    if previous is not None:
        prev_assignment_rows = (
            await session.scalars(
                select(Assignment).where(Assignment.publication_id == previous.id)
            )
        ).all()
        prev_confirmation_rows = (
            await session.scalars(
                select(Confirmation).where(Confirmation.publication_id == previous.id)
            )
        ).all()
        previous_confirmations = {
            row.employee_id: row.status for row in prev_confirmation_rows
        }
        for row in prev_assignment_rows:
            previous_assignments.setdefault(row.employee_id, []).append(
                (row.date.isoformat(), row.shift_id)
            )
        previous.status = "superseded"
    publication = Publication(
        id=new_id("pub_"),
        team_id=body.team_id,
        session_id=body.session_id,
        version=version,
        period_start=body.period_start,
        days=body.days,
        payload={"problem": body.problem, "solution": body.solution},
        result_hash=body.result_hash,
        published_by=body.published_by,
    )
    session.add(publication)
    await session.flush()
    employee_ids: set[str] = set()
    new_assignments: dict[str, list[tuple[str, str]]] = {}
    for item in body.solution.get("assignments", []):
        shift_id = str(item["shift_id"])
        employee_id = str(item["employee_id"])
        start, end = shifts[shift_id]
        session.add(
            Assignment(
                id=new_id("as_"),
                publication_id=publication.id,
                employee_id=employee_id,
                date=date.fromisoformat(str(item["date"])),
                shift_id=shift_id,
                start_time=start,
                end_time=end,
            )
        )
        new_assignments.setdefault(employee_id, []).append((str(item["date"]), shift_id))
        employee_ids.add(employee_id)
    employees = (
        await session.scalars(select(Employee).where(Employee.id.in_(employee_ids)))
    ).all()
    for employee in employees:
        # 未受影响（班次集合不变）且上一版本已确认的员工继承确认；其余重置为 pending。
        inherited = (
            previous is not None
            and previous_confirmations.get(employee.id) == "confirmed"
            and sorted(new_assignments.get(employee.id, []))
            == sorted(previous_assignments.get(employee.id, []))
        )
        session.add(
            Confirmation(
                publication_id=publication.id,
                employee_id=employee.id,
                status="confirmed" if inherited else "pending",
                responded_at=utcnow() if inherited else None,
            )
        )
        if employee.user_id and not inherited:
            session.add(
                Notification(
                    id=new_id("ntf_"),
                    user_id=employee.user_id,
                    type="publication",
                    title="班表已发布",
                    body=f"{body.period_start.isoformat()} 起 {body.days} 天班表已发布，请确认。",
                    link="/me",
                )
            )
    await session.commit()
    return {"publication_id": publication.id, "version": publication.version}


@router.get("/workforce/api/publications")
async def list_publications(
    team_id: str, session: SessionDep, identity: IdentityDep
) -> dict:
    await require_team_manager(session, identity, team_id)
    rows = (
        await session.scalars(
            select(Publication).where(Publication.team_id == team_id)
            .order_by(Publication.period_start.desc(), Publication.version.desc())
        )
    ).all()
    return {"items": [_payload(row) for row in rows]}


@router.get("/workforce/api/publications/{publication_id}")
async def publication_detail(
    publication_id: str, session: SessionDep, identity: IdentityDep
) -> dict:
    publication = await session.get(Publication, publication_id)
    if publication is None:
        raise HTTPException(status_code=404, detail="not_found")
    await require_team_manager(session, identity, publication.team_id)
    assignments = (
        await session.scalars(
            select(Assignment).where(Assignment.publication_id == publication_id)
            .order_by(Assignment.date, Assignment.start_time)
        )
    ).all()
    return {
        **_payload(publication),
        "assignments": [
            {
                "id": row.id,
                "employee_id": row.employee_id,
                "date": row.date.isoformat(),
                "shift_id": row.shift_id,
                "start_time": row.start_time,
                "end_time": row.end_time,
            }
            for row in assignments
        ],
    }


@router.post("/workforce/api/publications/{publication_id}/confirmations")
async def confirm(
    publication_id: str,
    body: ConfirmationIn,
    session: SessionDep,
    identity: IdentityDep,
) -> dict:
    employee = await session.scalar(select(Employee).where(Employee.user_id == identity.user_id))
    if employee is None:
        raise HTTPException(status_code=404, detail="not_found")
    row = await session.get(
        Confirmation, {"publication_id": publication_id, "employee_id": employee.id}
    )
    if row is None:
        raise HTTPException(status_code=404, detail="not_found")
    if body.action == "decline" and len(body.reason.strip()) < 4:
        raise HTTPException(status_code=422, detail="decline_reason_required")
    row.status = "confirmed" if body.action == "confirm" else "declined"
    row.reason = body.reason.strip()
    row.responded_at = utcnow()
    if row.status == "declined":
        publication = await session.get(Publication, publication_id)
        if publication is not None:
            manager_ids = (
                await session.scalars(
                    select(TeamManager.user_id).where(
                        TeamManager.team_id == publication.team_id
                    )
                )
            ).all()
            for manager_id in manager_ids:
                session.add(
                    Notification(
                        id=new_id("ntf_"),
                        user_id=manager_id,
                        type="decline",
                        title="员工拒绝了班表",
                        body=(
                            f"{employee.display_name} 拒绝了 "
                            f"{publication.period_start.isoformat()} 起的班表：{row.reason}"
                        ),
                        link="/workforce",
                    )
                )
    await session.commit()
    return {"publication_id": publication_id, "status": row.status, "reason": row.reason}
