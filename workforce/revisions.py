"""Derive a new publication version when an approved change alters a published schedule.

The leave flow (and later swaps) must not go through the orchestrator: the change is
a row-level removal on an existing schedule. This module keeps that derivation in one
place so confirmation inheritance stays identical to the publish path.
"""

import copy
import hashlib
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from common.ids import new_id
from workforce.models import Assignment, Confirmation, Employee, Notification, Publication


class InvalidPublicationPayload(RuntimeError):
    """The stored payload cannot be safely rewritten without diverging from the rows."""


def inherits_confirmation(
    previous_status: str | None,
    previous_assignments: list[tuple[str, str]],
    new_assignments: list[tuple[str, str]],
) -> bool:
    """Unchanged shift set plus a previous ``confirmed`` stays confirmed; anything else resets."""
    return previous_status == "confirmed" and sorted(new_assignments) == sorted(
        previous_assignments
    )


def _assignment_keys(rows: list[Assignment]) -> list[tuple[str, str]]:
    return [(row.date.isoformat(), row.shift_id) for row in rows]


def _result_hash(
    team_id: str, period_start: date, version: int, rows: list[Assignment]
) -> str:
    material = "|".join(
        [
            team_id,
            period_start.isoformat(),
            str(version),
            ",".join(sorted(f"{row.employee_id}:{row.date.isoformat()}:{row.shift_id}" for row in rows)),
        ]
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _without_employee_leave(
    payload: dict, employee_id: str, start: date, end: date
) -> dict:
    """Drop the matching entries from ``payload.solution.assignments`` so payload and rows agree.

    Unexpected structures raise ``ValueError`` (surfaced as a 500): silently keeping
    entries would leave the stored payload describing shifts the rows no longer have.
    """
    if not isinstance(payload, dict):
        raise InvalidPublicationPayload("payload must be an object")
    payload = copy.deepcopy(payload)
    solution = payload.get("solution")
    if solution is None:
        return payload
    if not isinstance(solution, dict):
        raise InvalidPublicationPayload("payload.solution must be an object")
    assignments = solution.get("assignments")
    if assignments is None:
        return payload
    if not isinstance(assignments, list):
        raise InvalidPublicationPayload("payload.solution.assignments must be a list")
    kept = []
    for item in assignments:
        if not isinstance(item, dict):
            raise InvalidPublicationPayload("payload assignment must be an object")
        if item.get("employee_id") != employee_id:
            kept.append(item)
            continue
        try:
            item_date = date.fromisoformat(str(item.get("date")))
        except ValueError as exc:
            raise InvalidPublicationPayload("payload assignment date is invalid") from exc
        if start <= item_date <= end:
            continue
        kept.append(item)
    solution["assignments"] = kept
    return payload


async def derive_publication_without_leave(
    session: AsyncSession,
    publication: Publication,
    employee_id: str,
    start: date,
    end: date,
    published_by: str,
) -> tuple[Publication, int] | None:
    """Publish version+1 without ``employee_id``'s assignments in ``[start, end]``.

    Returns the new publication and the removed row count, or ``None`` when this
    schedule has nothing in range for that employee.
    """
    previous_assignments = (
        await session.scalars(
            select(Assignment).where(Assignment.publication_id == publication.id)
        )
    ).all()
    removed = [
        row
        for row in previous_assignments
        if row.employee_id == employee_id and start <= row.date <= end
    ]
    if not removed:
        return None

    previous_confirmations = {
        row.employee_id: row.status
        for row in (
            await session.scalars(
                select(Confirmation).where(Confirmation.publication_id == publication.id)
            )
        ).all()
    }
    previous_by_employee: dict[str, list[tuple[str, str]]] = {}
    remaining: list[Assignment] = []
    for row in previous_assignments:
        if row.employee_id == employee_id and start <= row.date <= end:
            continue
        previous_by_employee.setdefault(row.employee_id, []).append(
            (row.date.isoformat(), row.shift_id)
        )
        remaining.append(row)

    version = (
        int(
            await session.scalar(
                select(func.max(Publication.version)).where(
                    Publication.team_id == publication.team_id,
                    Publication.period_start == publication.period_start,
                )
            )
            or publication.version
        )
        + 1
    )
    publication.status = "superseded"
    revision = Publication(
        id=new_id("pub_"),
        team_id=publication.team_id,
        session_id=publication.session_id,
        version=version,
        period_start=publication.period_start,
        days=publication.days,
        status="published",
        payload=_without_employee_leave(
            publication.payload if isinstance(publication.payload, dict) else {},
            employee_id,
            start,
            end,
        ),
        result_hash=_result_hash(
            publication.team_id, publication.period_start, version, remaining
        ),
        published_by=published_by,
    )
    session.add(revision)
    await session.flush()

    new_by_employee: dict[str, list[tuple[str, str]]] = {}
    for row in remaining:
        session.add(
            Assignment(
                id=new_id("as_"),
                publication_id=revision.id,
                employee_id=row.employee_id,
                date=row.date,
                shift_id=row.shift_id,
                start_time=row.start_time,
                end_time=row.end_time,
                locked=row.locked,
            )
        )
        new_by_employee.setdefault(row.employee_id, []).append(
            (row.date.isoformat(), row.shift_id)
        )

    employees = {
        row.id: row
        for row in (
            await session.scalars(
                select(Employee).where(Employee.id.in_(set(new_by_employee)))
            )
        ).all()
    }
    for current_id in sorted(new_by_employee):
        inherited = inherits_confirmation(
            previous_confirmations.get(current_id),
            previous_by_employee.get(current_id, []),
            new_by_employee[current_id],
        )
        session.add(
            Confirmation(
                publication_id=revision.id,
                employee_id=current_id,
                status="confirmed" if inherited else "pending",
            )
        )
        employee = employees.get(current_id)
        if employee is not None and employee.user_id and not inherited:
            session.add(
                Notification(
                    id=new_id("ntf_"),
                    user_id=employee.user_id,
                    type="publication",
                    title="班表已更新",
                    body=(
                        f"{revision.period_start.isoformat()} 起 {revision.days} 天班表已更新，"
                        "请确认。"
                    ),
                    link="/me",
                )
            )
    return revision, len(removed)
