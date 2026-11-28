"""Derive a new publication version when an approved change alters a published schedule.

Leave, swaps and gap fills must not go through the orchestrator: each is a row-level
mutation on an existing schedule. This module keeps that derivation in one place so
confirmation inheritance and payload consistency stay identical for every flow.
"""

import copy
import hashlib
from dataclasses import dataclass
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from common.ids import new_id
from workforce.models import Assignment, Confirmation, Employee, Notification, Publication


class InvalidPublicationPayload(RuntimeError):
    """The stored payload cannot be safely rewritten without diverging from the rows."""


@dataclass(frozen=True)
class RevisionChange:
    """Rows to drop and rows to add, keyed by (employee_id, date, shift_id)."""

    remove: tuple[tuple[str, date, str], ...] = ()
    add: tuple[tuple[str, date, str, str, str], ...] = ()


def inherits_confirmation(
    previous_status: str | None,
    previous_assignments: list[tuple[str, str]],
    new_assignments: list[tuple[str, str]],
) -> bool:
    """Unchanged shift set plus a previous ``confirmed`` stays confirmed; anything else resets."""
    return previous_status == "confirmed" and sorted(new_assignments) == sorted(
        previous_assignments
    )


def _result_hash(
    team_id: str,
    period_start: date,
    version: int,
    rows: list[tuple[str, date, str, str, str]],
) -> str:
    keys = ",".join(
        sorted(f"{employee}:{day.isoformat()}:{shift}" for employee, day, shift, _, _ in rows)
    )
    material = "|".join([team_id, period_start.isoformat(), str(version), keys])
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _apply_change(
    payload: dict,
    remove: set[tuple[str, date, str]],
    add: list[tuple[str, date, str, str, str]],
) -> dict:
    """Rewrite ``payload.solution.assignments`` so the stored payload matches the rows.

    Unexpected structures raise ``InvalidPublicationPayload`` (surfaced as a 500):
    silently keeping entries would leave the payload describing shifts that no longer exist.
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
        try:
            item_date = date.fromisoformat(str(item.get("date")))
        except ValueError as exc:
            raise InvalidPublicationPayload("payload assignment date is invalid") from exc
        key = (str(item.get("employee_id")), item_date, str(item.get("shift_id")))
        if key in remove:
            continue
        kept.append(item)
    for employee_id, day, shift_id, start_time, end_time in add:
        kept.append(
            {
                "employee_id": employee_id,
                "date": day.isoformat(),
                "shift_id": shift_id,
                "start_time": start_time,
                "end_time": end_time,
            }
        )
    solution["assignments"] = kept
    return payload


async def derive_publication(
    session: AsyncSession,
    publication: Publication,
    change: RevisionChange,
    published_by: str,
) -> tuple[Publication, int] | None:
    """Publish version+1 with ``change`` applied, or ``None`` when nothing actually changes."""
    previous_assignments = (
        await session.scalars(
            select(Assignment).where(Assignment.publication_id == publication.id)
        )
    ).all()
    existing_keys = {(row.employee_id, row.date, row.shift_id) for row in previous_assignments}
    remove = set(change.remove)
    additions = [
        item for item in change.add if (item[0], item[1], item[2]) not in existing_keys
    ]
    removed = [
        row for row in previous_assignments if (row.employee_id, row.date, row.shift_id) in remove
    ]
    if not removed and not additions:
        return None
    remaining = [
        row
        for row in previous_assignments
        if (row.employee_id, row.date, row.shift_id) not in remove
    ]

    previous_confirmations = {
        row.employee_id: row.status
        for row in (
            await session.scalars(
                select(Confirmation).where(Confirmation.publication_id == publication.id)
            )
        ).all()
    }
    previous_by_employee: dict[str, list[tuple[str, str]]] = {}
    for row in previous_assignments:
        previous_by_employee.setdefault(row.employee_id, []).append(
            (row.date.isoformat(), row.shift_id)
        )

    final_rows = [
        (row.employee_id, row.date, row.shift_id, row.start_time, row.end_time)
        for row in remaining
    ] + list(additions)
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
        payload=_apply_change(
            publication.payload if isinstance(publication.payload, dict) else {},
            remove,
            additions,
        ),
        result_hash=_result_hash(
            publication.team_id, publication.period_start, version, final_rows
        ),
        published_by=published_by,
    )
    session.add(revision)
    await session.flush()

    new_by_employee: dict[str, list[tuple[str, str]]] = {}
    locked_by_key = {
        (row.employee_id, row.date, row.shift_id): row.locked for row in remaining
    }
    for employee_id, day, shift_id, start_time, end_time in final_rows:
        session.add(
            Assignment(
                id=new_id("as_"),
                publication_id=revision.id,
                employee_id=employee_id,
                date=day,
                shift_id=shift_id,
                start_time=start_time,
                end_time=end_time,
                locked=locked_by_key.get((employee_id, day, shift_id), False),
            )
        )
        new_by_employee.setdefault(employee_id, []).append((day.isoformat(), shift_id))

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
    return revision, len(removed) + len(additions)


async def derive_publication_without_leave(
    session: AsyncSession,
    publication: Publication,
    employee_id: str,
    start: date,
    end: date,
    published_by: str,
) -> tuple[Publication, int] | None:
    """Leave adapter: drop every shift of one employee inside ``[start, end]``."""
    rows = (
        await session.scalars(
            select(Assignment).where(
                Assignment.publication_id == publication.id,
                Assignment.employee_id == employee_id,
                Assignment.date >= start,
                Assignment.date <= end,
            )
        )
    ).all()
    if not rows:
        return None
    return await derive_publication(
        session,
        publication,
        RevisionChange(
            remove=tuple((employee_id, row.date, row.shift_id) for row in rows)
        ),
        published_by,
    )
