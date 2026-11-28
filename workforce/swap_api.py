"""Swap and giveaway requests: colleague-to-colleague shift changes with manager approval."""

import logging
from collections import defaultdict
from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from common.ids import new_id
from workforce import revisions, shift_rules
from workforce.audit import record_audit
from workforce.auth import Identity, employee_for_user, get_identity, require_team_manager
from workforce.db import get_session
from workforce.models import (
    Assignment,
    Employee,
    Notification,
    Publication,
    SwapRequest,
    TeamManager,
    utcnow,
)

router = APIRouter(prefix="/workforce/api", tags=["workforce-swap"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
IdentityDep = Annotated[Identity, Depends(get_identity)]

logger = logging.getLogger(__name__)


class SwapIn(BaseModel):
    publication_id: str
    kind: Literal["swap", "giveaway"]
    target_employee_id: str
    date: date
    shift_id: str
    target_date: date | None = None
    target_shift_id: str | None = None
    reason: str = Field(default="", max_length=300)


class TargetDecisionIn(BaseModel):
    action: Literal["accept", "reject"]
    note: str = Field(default="", max_length=300)


class DecisionIn(BaseModel):
    action: Literal["approve", "reject"]
    note: str = Field(default="", max_length=300)


async def _require_employee(session: AsyncSession, identity: Identity) -> Employee:
    employee = await employee_for_user(session, identity.user_id)
    if employee is None:
        raise HTTPException(status_code=404, detail="not_found")
    return employee


async def _employees(session: AsyncSession, ids: set[str]) -> dict[str, Employee]:
    if not ids:
        return {}
    rows = (await session.scalars(select(Employee).where(Employee.id.in_(ids)))).all()
    return {row.id: row for row in rows}


def _employee_part(employee: Employee | None, employee_id: str) -> dict:
    return {
        "employee_id": employee_id,
        "employee_no": employee.employee_no if employee else "",
        "employee_name": employee.display_name if employee else "",
    }


def swap_payload(row: SwapRequest, employees: dict[str, Employee]) -> dict:
    return {
        "id": row.id,
        "team_id": row.team_id,
        "publication_id": row.publication_id,
        "kind": row.kind,
        "status": row.status,
        "requester": _employee_part(employees.get(row.requester_id), row.requester_id),
        "target": _employee_part(
            employees.get(row.target_employee_id), row.target_employee_id
        ),
        "date": row.date.isoformat(),
        "shift_id": row.shift_id,
        "target_date": row.target_date.isoformat() if row.target_date else None,
        "target_shift_id": row.target_shift_id,
        "reason": row.reason,
        "target_note": row.target_note,
        "approver_note": row.approver_note,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def _change_pairs(
    row: SwapRequest,
) -> tuple[list[tuple[str, date, str]], list[tuple[str, date, str]]]:
    """Shifts to remove and to add for this request."""
    remove = [(row.requester_id, row.date, row.shift_id)]
    add = [(row.target_employee_id, row.date, row.shift_id)]
    if row.kind == "swap" and row.target_date is not None and row.target_shift_id:
        remove.append((row.target_employee_id, row.target_date, row.target_shift_id))
        add.append((row.requester_id, row.target_date, row.target_shift_id))
    return remove, add


async def _validate(
    session: AsyncSession,
    publication: Publication,
    remove: list[tuple[str, date, str]],
    add: list[tuple[str, date, str]],
) -> list[dict]:
    assignments = (
        await session.scalars(
            select(Assignment).where(Assignment.publication_id == publication.id)
        )
    ).all()
    employee_ids = {employee_id for employee_id, _, _ in remove} | {
        employee_id for employee_id, _, _ in add
    }
    employees = await _employees(session, employee_ids)
    days = [day for _, day, _ in remove + list(add)]
    unavailable = await shift_rules.load_unavailable(
        session, employee_ids, min(days), max(days)
    )
    return shift_rules.validate_change(
        publication=publication,
        assignments=assignments,
        employees=employees,
        unavailable=unavailable,
        remove=remove,
        add=add,
    )


def _notify(session: AsyncSession, user_id: str | None, title: str, body: str) -> None:
    if not user_id:
        return
    session.add(
        Notification(
            id=new_id("ntf_"),
            user_id=user_id,
            type="swap",
            title=title,
            body=body,
            link="/me",
        )
    )


async def _notify_managers(session: AsyncSession, row: SwapRequest, body: str) -> None:
    manager_ids = (
        await session.scalars(
            select(TeamManager.user_id).where(TeamManager.team_id == row.team_id)
        )
    ).all()
    for manager_id in manager_ids:
        session.add(
            Notification(
                id=new_id("ntf_"),
                user_id=manager_id,
                type="swap",
                title="换班待审批",
                body=body,
                link="/workforce?tab=swaps",
            )
        )


def _audit(session: AsyncSession, identity: Identity, action: str, row: SwapRequest, extra: dict) -> None:
    record_audit(
        session,
        actor_user_id=identity.user_id,
        action=action,
        entity="swap_request",
        entity_id=row.id,
        detail={
            "request_id": row.id,
            "kind": row.kind,
            "requester_id": row.requester_id,
            "target_employee_id": row.target_employee_id,
            **extra,
        },
    )


async def _claim(
    session: AsyncSession, request_id: str, expect: str, status: str, **values
) -> bool:
    """Flip ``expect`` → ``status`` atomically so a double submit cannot both win."""
    result = await session.execute(
        update(SwapRequest)
        .where(SwapRequest.id == request_id, SwapRequest.status == expect)
        .values(status=status, **values)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


@router.get("/me/teammates")
async def list_teammates(session: SessionDep, identity: IdentityDep) -> dict:
    employee = await _require_employee(session, identity)
    rows = (
        await session.scalars(
            select(Employee)
            .where(
                Employee.team_id == employee.team_id,
                Employee.active.is_(True),
                Employee.id != employee.id,
            )
            .order_by(Employee.employee_no)
        )
    ).all()
    publication = await session.scalar(
        select(Publication)
        .where(
            Publication.team_id == employee.team_id,
            Publication.status == "published",
        )
        .order_by(Publication.published_at.desc(), Publication.version.desc())
        .limit(1)
    )
    # Employees may pick a colleague's shift for a swap, so expose that colleague's
    # shifts from the current publication (date/shift/time only, no cost or skills).
    assignments_by_employee: dict[str, list[dict]] = defaultdict(list)
    if publication is not None:
        for row in (
            await session.scalars(
                select(Assignment)
                .where(Assignment.publication_id == publication.id)
                .order_by(Assignment.date, Assignment.start_time)
            )
        ).all():
            assignments_by_employee[row.employee_id].append(
                {
                    "date": row.date.isoformat(),
                    "shift_id": row.shift_id,
                    "start_time": row.start_time,
                    "end_time": row.end_time,
                }
            )
    return {
        "publication_id": publication.id if publication is not None else None,
        "items": [
            {
                "employee_id": row.id,
                "employee_no": row.employee_no,
                "display_name": row.display_name,
                "assignments": assignments_by_employee.get(row.id, []),
            }
            for row in rows
        ],
    }


@router.post("/me/swap-requests", status_code=201)
async def submit_swap(
    body: SwapIn, session: SessionDep, identity: IdentityDep
) -> dict:
    employee = await _require_employee(session, identity)
    if body.kind == "giveaway":
        if body.target_date is not None or body.target_shift_id is not None:
            raise HTTPException(status_code=422, detail="invalid_swap_payload")
    elif body.target_date is None or body.target_shift_id is None:
        raise HTTPException(status_code=422, detail="invalid_swap_payload")
    if body.target_employee_id == employee.id:
        raise HTTPException(status_code=422, detail="invalid_swap_payload")
    target = await session.get(Employee, body.target_employee_id)
    if target is None or target.team_id != employee.team_id:
        raise HTTPException(status_code=404, detail="not_found")
    publication = await session.get(Publication, body.publication_id)
    if (
        publication is None
        or publication.team_id != employee.team_id
        or publication.status != "published"
    ):
        raise HTTPException(status_code=404, detail="not_found")

    row = SwapRequest(
        id=new_id("sw_"),
        team_id=employee.team_id,
        publication_id=publication.id,
        kind=body.kind,
        requester_id=employee.id,
        target_employee_id=target.id,
        date=body.date,
        shift_id=body.shift_id,
        target_date=body.target_date if body.kind == "swap" else None,
        target_shift_id=body.target_shift_id if body.kind == "swap" else None,
        reason=body.reason.strip(),
        status="pending_target",
    )
    remove, add = _change_pairs(row)
    violations = await _validate(session, publication, remove, add)
    if violations:
        raise HTTPException(
            status_code=422,
            detail={"code": "swap_rule_violation", "violations": violations},
        )

    session.add(row)
    await session.flush()
    _notify(
        session,
        target.user_id,
        "收到换班请求",
        f"{employee.display_name} 申请 {row.date.isoformat()} 的 {row.shift_id} 班次调整，请确认。",
    )
    _audit(
        session,
        identity,
        "swap.submit",
        row,
        {
            "date": row.date.isoformat(),
            "shift_id": row.shift_id,
            "target_date": row.target_date.isoformat() if row.target_date else None,
            "target_shift_id": row.target_shift_id,
        },
    )
    await session.commit()
    employees = {employee.id: employee, target.id: target}
    return {**swap_payload(row, employees), "validation": []}


@router.get("/me/swap-requests")
async def my_swap_requests(session: SessionDep, identity: IdentityDep) -> dict:
    employee = await _require_employee(session, identity)
    rows = (
        await session.scalars(
            select(SwapRequest)
            .where(
                (SwapRequest.requester_id == employee.id)
                | (SwapRequest.target_employee_id == employee.id)
            )
            .order_by(SwapRequest.created_at.desc(), SwapRequest.id.desc())
        )
    ).all()
    employees = await _employees(
        session, {row.requester_id for row in rows} | {row.target_employee_id for row in rows}
    )
    return {"items": [swap_payload(row, employees) for row in rows]}


@router.post("/swap-requests/{request_id}/target-decision")
async def target_decision(
    request_id: str,
    body: TargetDecisionIn,
    session: SessionDep,
    identity: IdentityDep,
) -> dict:
    row = await session.get(SwapRequest, request_id)
    if row is None:
        raise HTTPException(status_code=404, detail="not_found")
    employee = await employee_for_user(session, identity.user_id)
    if employee is None or employee.id != row.target_employee_id:
        raise HTTPException(status_code=404, detail="not_found")
    if row.status != "pending_target":
        raise HTTPException(status_code=409, detail="swap_already_decided")

    now = utcnow()
    new_status = "pending_manager" if body.action == "accept" else "rejected"
    if not await _claim(
        session, request_id, "pending_target", new_status,
        target_note=body.note.strip(), target_decided_at=now,
    ):
        raise HTTPException(status_code=409, detail="swap_already_decided")

    requester = await session.get(Employee, row.requester_id)
    if body.action == "accept":
        await _notify_managers(
            session,
            row,
            f"{employee.display_name} 已同意换班，"
            f"{row.date.isoformat()} 的 {row.shift_id} 班次待你批准。",
        )
        _audit(session, identity, "swap.target_accept", row, {"note": body.note.strip()})
    else:
        _notify(
            session,
            requester.user_id if requester else None,
            "换班请求被拒绝",
            f"{employee.display_name} 拒绝了 {row.date.isoformat()} 的换班请求。",
        )
        _audit(session, identity, "swap.target_reject", row, {"note": body.note.strip()})
    await session.commit()
    employees = await _employees(session, {row.requester_id, row.target_employee_id})
    return {**swap_payload(row, employees), "status": new_status}


@router.post("/me/swap-requests/{request_id}/cancel")
async def cancel_swap(
    request_id: str, session: SessionDep, identity: IdentityDep
) -> dict:
    row = await session.get(SwapRequest, request_id)
    if row is None:
        raise HTTPException(status_code=404, detail="not_found")
    employee = await employee_for_user(session, identity.user_id)
    if employee is None or employee.id != row.requester_id:
        raise HTTPException(status_code=404, detail="not_found")
    if row.status != "pending_target":
        raise HTTPException(status_code=409, detail="swap_already_decided")
    if not await _claim(session, request_id, "pending_target", "cancelled"):
        raise HTTPException(status_code=409, detail="swap_already_decided")

    target = await session.get(Employee, row.target_employee_id)
    _notify(
        session,
        target.user_id if target else None,
        "换班请求已撤回",
        f"{employee.display_name} 撤回了 {row.date.isoformat()} 的换班请求。",
    )
    _audit(session, identity, "swap.cancel", row, {})
    await session.commit()
    employees = await _employees(session, {row.requester_id, row.target_employee_id})
    return {**swap_payload(row, employees), "status": "cancelled"}


@router.get("/swap-requests")
async def list_swap_requests(
    team_id: str,
    session: SessionDep,
    identity: IdentityDep,
    status: str | None = Query(default=None),
) -> dict:
    await require_team_manager(session, identity, team_id)
    statement = select(SwapRequest).where(SwapRequest.team_id == team_id)
    if status:
        statement = statement.where(SwapRequest.status == status)
    rows = (await session.scalars(statement)).all()
    if not rows:
        return {"items": []}
    employees = await _employees(
        session, {row.requester_id for row in rows} | {row.target_employee_id for row in rows}
    )
    pending = [row for row in rows if row.status == "pending_manager"]
    publications = {
        row.id: row
        for row in (
            await session.scalars(
                select(Publication).where(
                    Publication.id.in_({row.publication_id for row in pending})
                )
            )
        ).all()
    } if pending else {}
    validation: dict[str, list[dict]] = {}
    if pending:
        assignments: dict[str, list[Assignment]] = defaultdict(list)
        publication_ids = {row.publication_id for row in pending}
        for assignment in (
            await session.scalars(
                select(Assignment).where(
                    Assignment.publication_id.in_(publication_ids)
                )
            )
        ).all():
            assignments[assignment.publication_id].append(assignment)
        dates = []
        for row in pending:
            dates.append(row.date)
            if row.target_date:
                dates.append(row.target_date)
        employee_ids = {row.requester_id for row in pending} | {
            row.target_employee_id for row in pending
        }
        unavailable = await shift_rules.load_unavailable(
            session, employee_ids, min(dates), max(dates)
        )
        for row in pending:
            publication = publications.get(row.publication_id)
            if publication is None or publication.status != "published":
                validation[row.id] = [
                    shift_rules.violation(
                        "publication_superseded", "班表已更新，需要重新核对后再批准"
                    )
                ]
                continue
            remove, add = _change_pairs(row)
            validation[row.id] = shift_rules.validate_change(
                publication=publication,
                assignments=assignments.get(publication.id, []),
                employees=employees,
                unavailable=unavailable,
                remove=remove,
                add=add,
            )
    items = [
        {**swap_payload(row, employees), "validation": validation.get(row.id, [])}
        for row in rows
    ]
    items.sort(
        key=lambda item: (
            item["status"] != "pending_manager",
            item["created_at"] or "",
        )
    )
    return {"items": items}


async def _current_publication(
    session: AsyncSession, row: SwapRequest
) -> Publication | None:
    publication = await session.get(Publication, row.publication_id)
    if publication is None:
        return None
    if publication.status == "published":
        return publication
    return await session.scalar(
        select(Publication)
        .where(
            Publication.team_id == publication.team_id,
            Publication.period_start == publication.period_start,
            Publication.status == "published",
        )
        .order_by(Publication.version.desc())
        .limit(1)
    )


@router.post("/swap-requests/{request_id}/decision")
async def decide_swap(
    request_id: str,
    body: DecisionIn,
    session: SessionDep,
    identity: IdentityDep,
) -> dict:
    row = await session.get(SwapRequest, request_id)
    if row is None:
        raise HTTPException(status_code=404, detail="not_found")
    await require_team_manager(session, identity, row.team_id)
    if row.status != "pending_manager":
        raise HTTPException(status_code=409, detail="swap_already_decided")

    note = body.note.strip()
    requester = await session.get(Employee, row.requester_id)
    target = await session.get(Employee, row.target_employee_id)
    if requester is None or target is None:
        raise HTTPException(status_code=404, detail="not_found")

    if body.action == "reject":
        if len(note) < 2:
            raise HTTPException(status_code=422, detail="decision_note_required")
        if not await _claim(
            session, request_id, "pending_manager", "rejected",
            approver_id=identity.user_id, approver_note=note, decided_at=utcnow(),
        ):
            raise HTTPException(status_code=409, detail="swap_already_decided")
        _notify(
            session, requester.user_id, "换班未通过", f"换班申请未通过：{note}"
        )
        _notify(session, target.user_id, "换班未通过", f"换班申请未通过：{note}")
        _audit(session, identity, "swap.reject", row, {"note": note})
        await session.commit()
        employees = {requester.id: requester, target.id: target}
        return {**swap_payload(row, employees), "status": "rejected"}

    publication = await _current_publication(session, row)
    if publication is None:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "swap_stale",
                "violations": [
                    shift_rules.violation(
                        "publication_superseded", "班表已更新，需要重新核对后再批准"
                    )
                ],
            },
        )
    remove, add = _change_pairs(row)
    violations = await _validate(session, publication, remove, add)
    if violations:
        raise HTTPException(
            status_code=409,
            detail={"code": "swap_stale", "violations": violations},
        )

    if not await _claim(
        session, request_id, "pending_manager", "approved",
        approver_id=identity.user_id, approver_note=note, decided_at=utcnow(),
    ):
        raise HTTPException(status_code=409, detail="swap_already_decided")

    declarations = shift_rules.shift_declarations(publication)
    add_rows = tuple(
        (
            employee_id,
            day,
            shift_id,
            str(declarations[shift_id].get("start", "")),
            str(declarations[shift_id].get("end", "")),
        )
        for employee_id, day, shift_id in add
    )
    try:
        derived = await revisions.derive_publication(
            session,
            publication,
            revisions.RevisionChange(remove=tuple(remove), add=add_rows),
            published_by=identity.user_id,
        )
        if derived is None:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "swap_stale",
                    "violations": [
                        shift_rules.violation(
                            "assignment_missing", "班次已变化，需要重新核对"
                        )
                    ],
                },
            )
        revision, _ = derived
        _notify(
            session, requester.user_id, "换班已批准", "换班已生效，班表已更新为最新版本。"
        )
        _notify(session, target.user_id, "换班已批准", "换班已生效，班表已更新为最新版本。")
        _audit(
            session,
            identity,
            "swap.approve",
            row,
            {
                "note": note,
                "publication_id": revision.id,
                "version": revision.version,
            },
        )
        record_audit(
            session,
            actor_user_id=identity.user_id,
            action="publication.swap_revision",
            entity="publication",
            entity_id=revision.id,
            detail={
                "request_id": row.id,
                "publication_id": revision.id,
                "version": revision.version,
            },
        )
        await session.commit()
    except IntegrityError:
        await session.rollback()
        logger.error("swap decision raced for request %s", request_id)
        raise HTTPException(status_code=409, detail="swap_conflict") from None
    except revisions.InvalidPublicationPayload as exc:
        await session.rollback()
        logger.error("publication payload is invalid while swapping: %s", exc)
        raise HTTPException(
            status_code=500, detail="invalid_publication_payload"
        ) from None
    employees = {requester.id: requester, target.id: target}
    return {
        **swap_payload(row, employees),
        "status": "approved",
        "publication_id": revision.id,
        "version": revision.version,
    }
