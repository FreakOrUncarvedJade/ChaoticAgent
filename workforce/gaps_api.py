"""Coverage gaps for a published schedule and rule-checked fill-ins.

Gaps are never stored: they are recomputed from ``analytics.coverage_summary`` so a new
version immediately yields the right numbers. Filling a gap reuses the shared
``shift_rules`` validator and the generic revision derivation.
"""

import logging
from datetime import date, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from workforce import analytics, revisions, shift_rules
from workforce.audit import record_audit
from workforce.auth import Identity, get_identity, require_team_manager
from workforce.db import get_session
from workforce.models import Assignment, Employee, Publication

router = APIRouter(prefix="/workforce/api", tags=["workforce-gaps"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
IdentityDep = Annotated[Identity, Depends(get_identity)]

logger = logging.getLogger(__name__)


class FillIn(BaseModel):
    date: date
    shift_id: str
    employee_id: str


async def _publication(session: AsyncSession, publication_id: str) -> Publication:
    publication = await session.get(Publication, publication_id)
    if publication is None:
        raise HTTPException(status_code=404, detail="not_found")
    return publication


async def _coverage(
    session: AsyncSession, publication: Publication
) -> tuple[list[Assignment], dict]:
    assignments = (
        await session.scalars(
            select(Assignment).where(Assignment.publication_id == publication.id)
        )
    ).all()
    employees = await analytics.employees_by_id(
        session, {row.employee_id for row in assignments}
    )
    try:
        coverage = analytics.coverage_summary(publication, assignments, employees)
    except analytics.InvalidShiftTime as exc:
        logger.error("publication %s has an invalid shift time: %s", publication.id, exc)
        raise HTTPException(status_code=500, detail="invalid_shift_time") from exc
    return list(assignments), coverage


def _gap_for(coverage: dict, day: date, shift_id: str) -> int:
    for row in coverage["items"]:
        if row["date"] == day.isoformat() and row["shift_id"] == shift_id:
            return row["gap"]
    return 0


def _required_skills(declaration: dict) -> list[str]:
    raw = declaration.get("required_skills")
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, str) and item]


@router.get("/publications/{publication_id}/gaps")
async def list_gaps(
    publication_id: str, session: SessionDep, identity: IdentityDep
) -> dict:
    publication = await _publication(session, publication_id)
    await require_team_manager(session, identity, publication.team_id)
    _, coverage = await _coverage(session, publication)
    declarations = shift_rules.shift_declarations(publication)
    items: list[dict] = []
    for row in coverage["items"]:
        if row["gap"] <= 0:
            continue
        declaration = declarations.get(row["shift_id"], {})
        items.append(
            {
                **row,
                "start_time": str(declaration.get("start", "")),
                "end_time": str(declaration.get("end", "")),
                "required_skills": _required_skills(declaration),
            }
        )
    return {
        "publication": {"id": publication.id, "version": publication.version},
        "basis": coverage["basis"],
        "items": items,
    }


def _week_start(value: date) -> date:
    return value - timedelta(days=value.weekday())


def _week_hours(
    assignments: list[Assignment], employee_id: str, day: date
) -> float:
    week = _week_start(day)
    total = 0.0
    for row in assignments:
        if row.employee_id != employee_id:
            continue
        if _week_start(row.date) != week:
            continue
        total += analytics.shift_hours(row.start_time, row.end_time)
    return round(total, 2)


@router.get("/publications/{publication_id}/gaps/candidates")
async def list_candidates(
    publication_id: str,
    session: SessionDep,
    identity: IdentityDep,
    day: Annotated[date, Query(alias="date")],
    shift_id: Annotated[str, Query()],
) -> dict:
    publication = await _publication(session, publication_id)
    await require_team_manager(session, identity, publication.team_id)
    if publication.status != "published":
        raise HTTPException(status_code=409, detail="publication_superseded")
    assignments, coverage = await _coverage(session, publication)
    declarations = shift_rules.shift_declarations(publication)
    declaration = declarations.get(shift_id)
    if declaration is None:
        raise HTTPException(status_code=422, detail="shift_not_found")
    if _gap_for(coverage, day, shift_id) <= 0:
        raise HTTPException(status_code=409, detail="gap_filled")

    employees = (
        await session.scalars(
            select(Employee)
            .where(Employee.team_id == publication.team_id)
            .order_by(Employee.employee_no)
        )
    ).all()
    employee_map = {row.id: row for row in employees}
    unavailable = await shift_rules.load_unavailable(
        session, set(employee_map), day, day
    )
    shift_hours = analytics.shift_hours(
        str(declaration.get("start", "")), str(declaration.get("end", ""))
    )

    candidates: list[dict] = []
    excluded: list[dict] = []
    for employee in employees:
        violations = shift_rules.validate_change(
            publication=publication,
            assignments=assignments,
            employees={employee.id: employee},
            unavailable=unavailable,
            remove=[],
            add=[(employee.id, day, shift_id)],
        )
        if violations:
            excluded.append(
                {
                    "employee_id": employee.id,
                    "employee_no": employee.employee_no,
                    "employee_name": employee.display_name,
                    "reason": violations[0]["message"],
                }
            )
            continue
        weekly = _week_hours(assignments, employee.id, day)
        candidates.append(
            {
                "employee_id": employee.id,
                "employee_no": employee.employee_no,
                "employee_name": employee.display_name,
                "weekly_hours": weekly,
                "hours_after": round(weekly + shift_hours, 2),
                "cost_delta": round(shift_hours * float(employee.hourly_cost), 2),
            }
        )

    candidates.sort(
        key=lambda row: (row["cost_delta"], row["hours_after"], row["employee_no"])
    )
    excluded.sort(key=lambda row: (row["employee_no"], row["employee_id"]))
    return {"items": candidates, "excluded": excluded}


@router.post("/publications/{publication_id}/gaps/fill")
async def fill_gap(
    publication_id: str,
    body: FillIn,
    session: SessionDep,
    identity: IdentityDep,
) -> dict:
    publication = await _publication(session, publication_id)
    await require_team_manager(session, identity, publication.team_id)
    if publication.status != "published":
        raise HTTPException(status_code=409, detail="publication_superseded")

    employee = await session.get(Employee, body.employee_id)
    if employee is None or employee.team_id != publication.team_id:
        raise HTTPException(status_code=404, detail="not_found")

    assignments, coverage = await _coverage(session, publication)
    if _gap_for(coverage, body.date, body.shift_id) <= 0:
        raise HTTPException(status_code=409, detail="gap_filled")

    declarations = shift_rules.shift_declarations(publication)
    declaration = declarations.get(body.shift_id)
    if declaration is None:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "not_eligible",
                "violations": [
                    shift_rules.violation("shift_not_found", "班次不在当前版本中")
                ],
            },
        )
    unavailable = await shift_rules.load_unavailable(
        session, {employee.id}, body.date, body.date
    )
    violations = shift_rules.validate_change(
        publication=publication,
        assignments=assignments,
        employees={employee.id: employee},
        unavailable=unavailable,
        remove=[],
        add=[(employee.id, body.date, body.shift_id)],
    )
    if violations:
        raise HTTPException(
            status_code=422,
            detail={"code": "not_eligible", "violations": violations},
        )

    try:
        derived = await revisions.derive_publication(
            session,
            publication,
            revisions.RevisionChange(
                add=(
                    (
                        employee.id,
                        body.date,
                        body.shift_id,
                        str(declaration.get("start", "")),
                        str(declaration.get("end", "")),
                    ),
                )
            ),
            published_by=identity.user_id,
        )
        if derived is None:
            raise HTTPException(status_code=409, detail="gap_filled")
        revision, _ = derived
        record_audit(
            session,
            actor_user_id=identity.user_id,
            action="publication.gap_fill",
            entity="publication",
            entity_id=revision.id,
            detail={
                "publication_id": revision.id,
                "version": revision.version,
                "date": body.date.isoformat(),
                "shift_id": body.shift_id,
                "employee_id": employee.id,
            },
        )
        await session.commit()
    except IntegrityError:
        await session.rollback()
        logger.error("gap fill raced for publication %s", publication_id)
        raise HTTPException(status_code=409, detail="gap_filled") from None
    except revisions.InvalidPublicationPayload as exc:
        await session.rollback()
        logger.error("publication payload is invalid while filling a gap: %s", exc)
        raise HTTPException(
            status_code=500, detail="invalid_publication_payload"
        ) from None

    return {
        "publication_id": revision.id,
        "version": revision.version,
        "date": body.date.isoformat(),
        "shift_id": body.shift_id,
        "employee_id": employee.id,
    }
