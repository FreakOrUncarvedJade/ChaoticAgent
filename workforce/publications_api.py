import logging
from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from common.errors import ConflictError, ValidationError
from common.ids import new_id
from constraints.dsl.models import parse_hhmm
from workforce import analytics, revisions
from workforce.audit import record_audit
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

logger = logging.getLogger(__name__)


class PublishIn(BaseModel):
    team_id: str = Field(min_length=1, max_length=40)
    session_id: str = Field(min_length=1, max_length=40)
    period_start: date
    days: int = Field(ge=1, le=56)
    problem: dict
    solution: dict
    result_hash: str = Field(min_length=8, max_length=64)
    published_by: str = Field(default="", max_length=40)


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


def _is_hhmm(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        parse_hhmm(value)
    except ValueError:
        return False
    return True


def _validate_payload(
    body: PublishIn,
) -> tuple[dict[str, tuple[str, str]], list[dict], list[dict]]:
    """Validate shifts and assignments without touching the database."""
    errors: list[dict] = []
    shifts: dict[str, tuple[str, str]] = {}
    raw_shifts = body.problem.get("shifts", [])
    if not isinstance(raw_shifts, list):
        errors.append({"field": "problem.shifts", "message": "must_be_list"})
        raw_shifts = []
    for index, shift in enumerate(raw_shifts):
        if not isinstance(shift, dict):
            errors.append({"field": f"problem.shifts[{index}]", "message": "must_be_object"})
            continue
        shift_id = str(shift.get("id") or "")
        start = shift.get("start")
        end = shift.get("end")
        if not shift_id:
            errors.append({"field": f"problem.shifts[{index}].id", "message": "required"})
        if not _is_hhmm(start):
            errors.append({"field": f"problem.shifts[{index}].start", "message": "invalid_time"})
            continue
        if not _is_hhmm(end):
            errors.append({"field": f"problem.shifts[{index}].end", "message": "invalid_time"})
            continue
        if shift_id:
            shifts[shift_id] = (start, end)

    raw_assignments = body.solution.get("assignments", [])
    if not isinstance(raw_assignments, list):
        errors.append({"field": "solution.assignments", "message": "must_be_list"})
        raw_assignments = []
    if not raw_assignments:
        errors.append({"field": "solution.assignments", "message": "empty_schedule"})
    parsed: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    for index, item in enumerate(raw_assignments):
        if not isinstance(item, dict):
            errors.append(
                {"field": f"solution.assignments[{index}]", "message": "must_be_object"}
            )
            continue
        employee_id = item.get("employee_id")
        shift_id = item.get("shift_id")
        raw_date = item.get("date")
        errors_before = len(errors)
        if not isinstance(employee_id, str) or not employee_id:
            errors.append(
                {
                    "field": f"solution.assignments[{index}].employee_id",
                    "message": "required",
                }
            )
        if not isinstance(shift_id, str) or not shift_id:
            errors.append(
                {"field": f"solution.assignments[{index}].shift_id", "message": "required"}
            )
        elif shift_id not in shifts:
            errors.append(
                {
                    "field": f"solution.assignments[{index}].shift_id",
                    "message": "unknown_shift_id",
                    "value": shift_id,
                }
            )
        if not isinstance(raw_date, str) or not raw_date:
            errors.append(
                {"field": f"solution.assignments[{index}].date", "message": "required"}
            )
        else:
            try:
                assigned_date = date.fromisoformat(raw_date)
            except ValueError:
                errors.append(
                    {"field": f"solution.assignments[{index}].date", "message": "invalid_date"}
                )
        if len(errors) != errors_before:
            continue
        key = (employee_id, assigned_date.isoformat(), shift_id)
        if key in seen:
            errors.append(
                {"field": f"solution.assignments[{index}]", "message": "duplicate_assignment"}
            )
            continue
        seen.add(key)
        start, end = shifts[shift_id]
        parsed.append(
            {
                "employee_id": employee_id,
                "date": assigned_date,
                "shift_id": shift_id,
                "start": start,
                "end": end,
            }
        )
    return shifts, parsed, errors


async def _find_publication_by_hash(
    session: AsyncSession, result_hash: str
) -> Publication | None:
    return await session.scalar(
        select(Publication).where(Publication.result_hash == result_hash)
    )


@router.post(
    "/internal/publications",
    status_code=201,
    dependencies=[Depends(require_service_token)],
)
async def publish(body: PublishIn, session: SessionDep, response: Response) -> dict:
    existing = await _find_publication_by_hash(session, body.result_hash)
    if existing is not None:
        if (
            existing.team_id != body.team_id
            or existing.session_id != body.session_id
            or existing.period_start != body.period_start
        ):
            raise HTTPException(status_code=409, detail="result_hash_conflict")
        if existing.status != "published":
            raise HTTPException(status_code=409, detail="publication_superseded")
        response.status_code = 200
        return {"publication_id": existing.id, "version": existing.version}

    _, parsed_assignments, errors = _validate_payload(body)
    team_employees = (
        await session.scalars(select(Employee).where(Employee.team_id == body.team_id))
    ).all()
    employees_by_id = {employee.id: employee for employee in team_employees}
    for employee_id in sorted({item["employee_id"] for item in parsed_assignments}):
        if employee_id not in employees_by_id:
            errors.append(
                {
                    "field": "solution.assignments",
                    "message": "employee_not_in_team",
                    "value": employee_id,
                }
            )
    if errors:
        raise ValidationError("invalid_publication", details={"errors": errors})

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
    previous_responded_at: dict[str, datetime | None] = {}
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
        previous_responded_at = {
            row.employee_id: row.responded_at for row in prev_confirmation_rows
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
    try:
        session.add(publication)
        await session.flush()
        new_assignments: dict[str, list[tuple[str, str]]] = {}
        for item in parsed_assignments:
            employee_id = item["employee_id"]
            session.add(
                Assignment(
                    id=new_id("as_"),
                    publication_id=publication.id,
                    employee_id=employee_id,
                    date=item["date"],
                    shift_id=item["shift_id"],
                    start_time=item["start"],
                    end_time=item["end"],
                )
            )
            new_assignments.setdefault(employee_id, []).append(
                (item["date"].isoformat(), item["shift_id"])
            )
        for employee_id in sorted(new_assignments):
            employee = employees_by_id[employee_id]
            # 未受影响（班次集合不变）且上一版本已确认的员工继承确认；其余重置为 pending。
            inherited = revisions.inherits_confirmation(
                previous_confirmations.get(employee.id) if previous is not None else None,
                previous_assignments.get(employee.id, []),
                new_assignments.get(employee.id, []),
            )
            session.add(
                Confirmation(
                    publication_id=publication.id,
                    employee_id=employee.id,
                    status="confirmed" if inherited else "pending",
                    responded_at=previous_responded_at.get(employee.id) if inherited else None,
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
        # 上一版有班次、新版没有的员工同样属于“受影响员工”：重置为 pending 并通知。
        for employee_id in sorted(set(previous_assignments) - set(new_assignments)):
            employee = employees_by_id.get(employee_id)
            if employee is None:
                continue
            session.add(
                Confirmation(
                    publication_id=publication.id,
                    employee_id=employee_id,
                    status="pending",
                )
            )
            if employee.user_id:
                session.add(
                    Notification(
                        id=new_id("ntf_"),
                        user_id=employee.user_id,
                        type="publication",
                        title="班表已更新",
                        body=(
                            f"{body.period_start.isoformat()} 起 {body.days} 天班表已发布，"
                            "你本周期暂无班次。"
                        ),
                        link="/me",
                    )
                )
        record_audit(
            session,
            actor_user_id=body.published_by or "orchestrator",
            action="publication.publish",
            entity="publication",
            entity_id=publication.id,
            detail={
                "team_id": body.team_id,
                "session_id": body.session_id,
                "version": version,
                "period_start": body.period_start.isoformat(),
                "days": body.days,
                "assigned_employees": len(new_assignments),
                "removed_employees": len(set(previous_assignments) - set(new_assignments)),
            },
        )
        await session.commit()
    except IntegrityError:
        # flush/commit 阶段并发同 hash 冲突：回滚后按 hash 重查并给出确定语义。
        await session.rollback()
        existing = await _find_publication_by_hash(session, body.result_hash)
        if (
            existing is not None
            and existing.team_id == body.team_id
            and existing.session_id == body.session_id
            and existing.period_start == body.period_start
        ):
            if existing.status != "published":
                raise HTTPException(
                    status_code=409, detail="publication_superseded"
                ) from None
            response.status_code = 200
            return {"publication_id": existing.id, "version": existing.version}
        raise ConflictError("publication_conflict") from None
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
    confirmations = (
        await session.scalars(
            select(Confirmation).where(Confirmation.publication_id == publication_id)
        )
    ).all()
    employee_ids = {row.employee_id for row in assignments} | {
        row.employee_id for row in confirmations
    }
    employees = {
        row.id: row
        for row in (
            await session.scalars(select(Employee).where(Employee.id.in_(employee_ids)))
        ).all()
    }
    return {
        **_payload(publication),
        "assignments": [
            {
                "id": row.id,
                "employee_id": row.employee_id,
                "employee_no": employees[row.employee_id].employee_no
                if row.employee_id in employees
                else "",
                "employee_name": employees[row.employee_id].display_name
                if row.employee_id in employees
                else "",
                "date": row.date.isoformat(),
                "shift_id": row.shift_id,
                "start_time": row.start_time,
                "end_time": row.end_time,
            }
            for row in assignments
        ],
        "confirmations": [
            {
                "employee_id": row.employee_id,
                "employee_name": employees[row.employee_id].display_name
                if row.employee_id in employees
                else "",
                "status": row.status,
                "reason": row.reason,
                "responded_at": row.responded_at.isoformat() if row.responded_at else None,
            }
            for row in sorted(confirmations, key=lambda item: item.employee_id)
        ],
    }


async def _analytics_metrics(
    session: AsyncSession, publication: Publication
) -> dict:
    assignments = (
        await session.scalars(
            select(Assignment).where(Assignment.publication_id == publication.id)
        )
    ).all()
    all_employees = (
        await session.scalars(select(Employee).where(Employee.team_id == publication.team_id))
    ).all()
    employees = {row.id: row for row in all_employees}
    try:
        return {
            "cost": analytics.cost_summary(assignments, employees),
            "coverage": analytics.coverage_summary(publication, assignments, employees),
            "fairness": analytics.fairness_summary(assignments, employees),
        }
    except analytics.InvalidShiftTime as exc:
        logger.error(
            "publication %s has an invalid assignment time: %s", publication.id, exc
        )
        raise HTTPException(status_code=500, detail="invalid_shift_time") from exc


@router.get("/workforce/api/publications/{publication_id}/analytics")
async def publication_analytics(
    publication_id: str, session: SessionDep, identity: IdentityDep
) -> dict:
    publication = await session.get(Publication, publication_id)
    if publication is None:
        raise HTTPException(status_code=404, detail="not_found")
    await require_team_manager(session, identity, publication.team_id)

    metrics = await _analytics_metrics(session, publication)
    previous = await session.scalar(
        select(Publication)
        .where(
            Publication.team_id == publication.team_id,
            Publication.period_start == publication.period_start,
            Publication.version < publication.version,
        )
        .order_by(Publication.version.desc())
        .limit(1)
    )
    previous_payload = None
    if previous is not None:
        previous_metrics = await _analytics_metrics(session, previous)
        previous_payload = {
            "publication_id": previous.id,
            "version": previous.version,
            "cost_delta": round(
                metrics["cost"]["total"] - previous_metrics["cost"]["total"], 2
            ),
            "hours_delta": round(
                metrics["cost"]["hours"] - previous_metrics["cost"]["hours"], 2
            ),
            "total_gap_delta": metrics["coverage"]["total_gap"]
            - previous_metrics["coverage"]["total_gap"],
        }
    return {
        "publication": {
            "id": publication.id,
            "version": publication.version,
            "period_start": publication.period_start.isoformat(),
            "days": publication.days,
            "status": publication.status,
        },
        **metrics,
        "previous": previous_payload,
    }


@router.post("/workforce/api/publications/{publication_id}/confirmations")
async def confirm(
    publication_id: str,
    body: ConfirmationIn,
    session: SessionDep,
    identity: IdentityDep,
) -> dict:
    publication = await session.get(Publication, publication_id)
    if publication is None:
        raise HTTPException(status_code=404, detail="not_found")
    if publication.status != "published":
        raise HTTPException(status_code=409, detail="publication_superseded")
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
        manager_ids = (
            await session.scalars(
                select(TeamManager.user_id).where(TeamManager.team_id == publication.team_id)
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
    record_audit(
        session,
        actor_user_id=identity.user_id,
        action="publication.confirm" if body.action == "confirm" else "publication.decline",
        entity="publication",
        entity_id=publication_id,
        detail={
            "employee_id": employee.id,
            "status": row.status,
            "reason": row.reason,
        },
    )
    await session.commit()
    return {"publication_id": publication_id, "status": row.status, "reason": row.reason}
