"""Leave requests: employee submission, manager review and the resulting schedule revision."""

import logging
from datetime import date, datetime, timedelta
from typing import Annotated
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from common.ids import new_id
from workforce import revisions
from workforce.audit import record_audit
from workforce.auth import Identity, employee_for_user, get_identity, require_team_manager
from workforce.db import get_session
from workforce.models import (
    Assignment,
    Availability,
    Employee,
    LeaveRequest,
    Notification,
    Publication,
    Team,
    TeamManager,
    utcnow,
)

router = APIRouter(prefix="/workforce/api", tags=["workforce-leave"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
IdentityDep = Annotated[Identity, Depends(get_identity)]

logger = logging.getLogger(__name__)

OPEN_STATUSES = ("pending", "approved")


class LeaveIn(BaseModel):
    start_date: date
    end_date: date
    reason: str = Field(default="", max_length=300)


class DecisionIn(BaseModel):
    action: str = Field(pattern="^(approve|reject)$")
    note: str = Field(default="", max_length=300)


def team_today(team: Team) -> date:
    try:
        zone = ZoneInfo(team.timezone)
    except ZoneInfoNotFoundError as exc:
        logger.error("team %s has an invalid timezone %s", team.id, team.timezone)
        raise HTTPException(status_code=500, detail="invalid_timezone") from exc
    return datetime.now(zone).date()


def _request_payload(row: LeaveRequest, employee: Employee | None) -> dict:
    return {
        "id": row.id,
        "employee_id": row.employee_id,
        "employee_no": employee.employee_no if employee is not None else "",
        "employee_name": employee.display_name if employee is not None else "",
        "team_id": row.team_id,
        "start_date": row.start_date.isoformat(),
        "end_date": row.end_date.isoformat(),
        "reason": row.reason,
        "status": row.status,
        "decision_note": row.decision_note,
        "decided_by": row.decided_by,
        "decided_at": row.decided_at.isoformat() if row.decided_at else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def impact_payload(
    employee_id: str,
    start: date,
    end: date,
    publications: list[Publication],
    assignments: list[Assignment],
) -> dict:
    """Assignments of one employee inside ``[start, end]`` for published schedules.

    Pure so the submit path and the manager list compute the same preview from
    batched rows instead of issuing per-request queries.
    """
    by_publication: dict[str, list[Assignment]] = {}
    for row in assignments:
        by_publication.setdefault(row.publication_id, []).append(row)
    items: list[dict] = []
    for publication in publications:
        period_end = publication.period_start + timedelta(days=publication.days - 1)
        if publication.period_start > end or period_end < start:
            continue
        rows = [
            row
            for row in by_publication.get(publication.id, [])
            if row.employee_id == employee_id and start <= row.date <= end
        ]
        if not rows:
            continue
        rows.sort(key=lambda row: (row.date, row.start_time))
        items.append(
            {
                "publication_id": publication.id,
                "version": publication.version,
                "assignments": [
                    {
                        "date": row.date.isoformat(),
                        "shift_id": row.shift_id,
                        "start_time": row.start_time,
                        "end_time": row.end_time,
                    }
                    for row in rows
                ],
            }
        )
    return {
        "publications": items,
        "assignment_count": sum(len(item["assignments"]) for item in items),
    }


async def _published_publications(
    session: AsyncSession, team_id: str
) -> list[Publication]:
    return (
        await session.scalars(
            select(Publication).where(
                Publication.team_id == team_id,
                Publication.status == "published",
            )
        )
    ).all()


async def _impact_for_employee(
    session: AsyncSession,
    employee: Employee,
    start: date,
    end: date,
    publications: list[Publication] | None = None,
) -> dict:
    publications = publications or await _published_publications(session, employee.team_id)
    publication_ids = [row.id for row in publications]
    assignments = (
        await session.scalars(
            select(Assignment).where(
                Assignment.publication_id.in_(publication_ids),
                Assignment.employee_id == employee.id,
                Assignment.date >= start,
                Assignment.date <= end,
            )
        )
    ).all()
    return impact_payload(employee.id, start, end, publications, assignments)


async def _require_employee(session: AsyncSession, identity: Identity) -> Employee:
    employee = await employee_for_user(session, identity.user_id)
    if employee is None:
        raise HTTPException(status_code=404, detail="not_found")
    return employee


async def _notify_managers(
    session: AsyncSession, request: LeaveRequest, employee: Employee
) -> None:
    manager_ids = (
        await session.scalars(
            select(TeamManager.user_id).where(TeamManager.team_id == request.team_id)
        )
    ).all()
    body = (
        f"{employee.display_name} 申请 {request.start_date.isoformat()} 至 "
        f"{request.end_date.isoformat()} 请假：{request.reason}"
    )
    for manager_id in manager_ids:
        session.add(
            Notification(
                id=new_id("ntf_"),
                user_id=manager_id,
                type="leave",
                title="新的请假申请",
                body=body,
                link="/workforce?tab=leaves",
            )
        )


def record_leave_audit(
    session: AsyncSession,
    identity: Identity,
    action: str,
    *,
    request_id: str,
    employee_id: str,
    team_id: str,
    extra: dict,
) -> None:
    record_audit(
        session,
        actor_user_id=identity.user_id,
        action=action,
        entity="leave_request",
        entity_id=request_id,
        detail={
            "request_id": request_id,
            "employee_id": employee_id,
            "team_id": team_id,
            **extra,
        },
    )


async def _claim(
    session: AsyncSession,
    request_id: str,
    status: str,
    note: str,
    actor: str,
    decided_at: datetime,
) -> bool:
    """Flip pending→decided with a conditional UPDATE so a double submit cannot both win."""
    result = await session.execute(
        update(LeaveRequest)
        .where(LeaveRequest.id == request_id, LeaveRequest.status == "pending")
        .values(
            status=status,
            decision_note=note,
            decided_by=actor,
            decided_at=decided_at,
        )
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


async def _overlapping_request(
    session: AsyncSession, employee_id: str, start: date, end: date
) -> LeaveRequest | None:
    return await session.scalar(
        select(LeaveRequest)
        .where(
            LeaveRequest.employee_id == employee_id,
            LeaveRequest.status.in_(OPEN_STATUSES),
            LeaveRequest.start_date <= end,
            LeaveRequest.end_date >= start,
        )
        .limit(1)
    )


@router.post("/me/leave-requests", status_code=201)
async def submit_leave(
    body: LeaveIn, session: SessionDep, identity: IdentityDep
) -> dict:
    employee = await _require_employee(session, identity)
    reason = body.reason.strip()
    if len(reason) < 2:
        raise HTTPException(status_code=422, detail="leave_reason_required")
    if body.start_date > body.end_date:
        raise HTTPException(status_code=422, detail="invalid_date_range")
    team = await session.get(Team, employee.team_id)
    if team is None:
        raise HTTPException(status_code=404, detail="not_found")
    if body.start_date < team_today(team):
        raise HTTPException(status_code=422, detail="leave_in_past")
    if await _overlapping_request(session, employee.id, body.start_date, body.end_date):
        raise HTTPException(status_code=409, detail="leave_overlap")

    impact = await _impact_for_employee(
        session, employee, body.start_date, body.end_date
    )
    request = LeaveRequest(
        id=new_id("lv_"),
        employee_id=employee.id,
        team_id=employee.team_id,
        start_date=body.start_date,
        end_date=body.end_date,
        reason=reason,
    )
    session.add(request)
    await session.flush()
    await _notify_managers(session, request, employee)
    record_leave_audit(
        session,
        identity,
        "leave.submit",
        request_id=request.id,
        employee_id=request.employee_id,
        team_id=request.team_id,
        extra={"start": body.start_date.isoformat(), "end": body.end_date.isoformat()},
    )
    await session.commit()
    return {**_request_payload(request, employee), "impact": impact}


@router.get("/me/leave-requests")
async def my_leave_requests(session: SessionDep, identity: IdentityDep) -> dict:
    employee = await _require_employee(session, identity)
    rows = (
        await session.scalars(
            select(LeaveRequest)
            .where(LeaveRequest.employee_id == employee.id)
            .order_by(LeaveRequest.created_at.desc(), LeaveRequest.id.desc())
        )
    ).all()
    return {"items": [_request_payload(row, employee) for row in rows]}


@router.get("/leave-requests")
async def list_leave_requests(
    team_id: str,
    session: SessionDep,
    identity: IdentityDep,
    status: str | None = Query(default=None),
) -> dict:
    await require_team_manager(session, identity, team_id)
    statement = select(LeaveRequest).where(LeaveRequest.team_id == team_id)
    if status:
        statement = statement.where(LeaveRequest.status == status)
    rows = (await session.scalars(statement)).all()
    if not rows:
        return {"items": []}

    employee_ids = {row.employee_id for row in rows}
    employees = {
        row.id: row
        for row in (
            await session.scalars(select(Employee).where(Employee.id.in_(employee_ids)))
        ).all()
    }
    publications = await _published_publications(session, team_id)
    publication_ids = [publication.id for publication in publications]
    start = min(row.start_date for row in rows)
    end = max(row.end_date for row in rows)
    assignments = (
        await session.scalars(
            select(Assignment).where(
                Assignment.publication_id.in_(publication_ids),
                Assignment.employee_id.in_(employee_ids),
                Assignment.date >= start,
                Assignment.date <= end,
            )
        )
    ).all()

    items = [
        {
            **_request_payload(row, employees.get(row.employee_id)),
            "impact": impact_payload(
                row.employee_id, row.start_date, row.end_date, publications, assignments
            ),
        }
        for row in rows
    ]
    items.sort(
        key=lambda item: (
            item["status"] != "pending",
            item["created_at"] or "",
        )
    )
    return {"items": items}


@router.post("/leave-requests/{request_id}/decision")
async def decide_leave(
    request_id: str,
    body: DecisionIn,
    session: SessionDep,
    identity: IdentityDep,
) -> dict:
    request_row = await session.get(LeaveRequest, request_id)
    if request_row is None:
        raise HTTPException(status_code=404, detail="not_found")
    await require_team_manager(session, identity, request_row.team_id)
    if request_row.status != "pending":
        raise HTTPException(status_code=409, detail="leave_already_decided")

    # Snapshot the fields we need: the conditional UPDATE below bypasses the ORM
    # instance (synchronize_session=False), so nothing after it may read the object.
    request_id_value = request_row.id
    employee_id = request_row.employee_id
    team_id = request_row.team_id
    start = request_row.start_date
    end = request_row.end_date
    reason = request_row.reason
    employee = await session.get(Employee, employee_id)
    if employee is None:
        raise HTTPException(status_code=404, detail="not_found")
    note = body.note.strip()
    dates = {"start": start.isoformat(), "end": end.isoformat()}

    if body.action == "reject":
        if len(note) < 2:
            raise HTTPException(status_code=422, detail="decision_note_required")
        if not await _claim(
            session, request_id_value, "rejected", note, identity.user_id, utcnow()
        ):
            raise HTTPException(status_code=409, detail="leave_already_decided")
        if employee.user_id:
            session.add(
                Notification(
                    id=new_id("ntf_"),
                    user_id=employee.user_id,
                    type="leave",
                    title="请假未通过",
                    body=f"{dates['start']} 至 {dates['end']} 的请假未通过：{note}",
                    link="/me",
                )
            )
        record_leave_audit(
            session,
            identity,
            "leave.reject",
            request_id=request_id_value,
            employee_id=employee_id,
            team_id=team_id,
            extra={**dates, "note": note, "revisions": []},
        )
        await session.commit()
        return {
            "id": request_id_value,
            "status": "rejected",
            "decision_note": note,
            "revisions": [],
        }

    team = await session.get(Team, team_id)
    if team is None:
        raise HTTPException(status_code=404, detail="not_found")
    if end < team_today(team):
        raise HTTPException(status_code=409, detail="leave_expired")
    approved_overlap = await session.scalar(
        select(LeaveRequest.id)
        .where(
            LeaveRequest.employee_id == employee_id,
            LeaveRequest.status == "approved",
            LeaveRequest.id != request_id_value,
            LeaveRequest.start_date <= end,
            LeaveRequest.end_date >= start,
        )
        .limit(1)
    )
    if approved_overlap is not None:
        raise HTTPException(status_code=409, detail="leave_overlap")

    if not await _claim(
        session, request_id_value, "approved", note, identity.user_id, utcnow()
    ):
        raise HTTPException(status_code=409, detail="leave_already_decided")

    availability = Availability(
        id=new_id("av_"),
        employee_id=employee_id,
        start_date=start,
        end_date=end,
        kind="unavailable",
        note=reason,
        status="active",
        created_by=identity.user_id,
    )
    session.add(availability)

    revision_items: list[dict] = []
    # The derivation flushes inside the loop, so the integrity guard must wrap it
    # (a concurrent revision of the same period collides on version or result_hash).
    try:
        publications = await _published_publications(session, team_id)
        for publication in publications:
            derived = await revisions.derive_publication_without_leave(
                session,
                publication,
                employee_id,
                start,
                end,
                published_by=identity.user_id,
            )
            if derived is None:
                continue
            revision, removed = derived
            revision_items.append(
                {
                    "publication_id": revision.id,
                    "version": revision.version,
                    "removed_assignments": removed,
                }
            )
            record_audit(
                session,
                actor_user_id=identity.user_id,
                action="publication.leave_revision",
                entity="publication",
                entity_id=revision.id,
                detail={
                    "leave_request_id": request_id_value,
                    "publication_id": revision.id,
                    "version": revision.version,
                    "removed_assignments": removed,
                },
            )

        if employee.user_id:
            body_text = f"{dates['start']} 至 {dates['end']} 请假已批准"
            if revision_items:
                versions = "、".join(f"v{item['version']}" for item in revision_items)
                body_text += f"，班表已更新为 {versions}"
            session.add(
                Notification(
                    id=new_id("ntf_"),
                    user_id=employee.user_id,
                    type="leave",
                    title="请假已批准",
                    body=body_text,
                    link="/me",
                )
            )
        record_leave_audit(
            session,
            identity,
            "leave.approve",
            request_id=request_id_value,
            employee_id=employee_id,
            team_id=team_id,
            extra={**dates, "note": note, "revisions": revision_items},
        )
        await session.commit()
    except IntegrityError:
        await session.rollback()
        logger.error("leave decision raced for request %s", request_id_value)
        raise HTTPException(status_code=409, detail="leave_decision_conflict") from None
    except revisions.InvalidPublicationPayload as exc:
        await session.rollback()
        logger.error("publication payload is invalid while revising: %s", exc)
        raise HTTPException(
            status_code=500, detail="invalid_publication_payload"
        ) from None
    return {
        "id": request_id_value,
        "status": "approved",
        "availability_id": availability.id,
        "revisions": revision_items,
    }
