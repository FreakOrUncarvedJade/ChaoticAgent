"""Hard rules for changing a published schedule.

Shared by swap submission, swap approval and gap filling so a shift can never move
into a state the three flows would disagree about.
"""

from collections import defaultdict
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from workforce.analytics import shift_hours
from workforce.models import Assignment, Availability, Employee, Publication


def violation(code: str, message: str) -> dict:
    return {"code": code, "message": message}


def _employee_label(employee: Employee | None, employee_id: str) -> str:
    if employee is None:
        return employee_id
    return employee.display_name or employee.employee_no or employee_id


def shift_declarations(publication: Publication) -> dict[str, dict]:
    payload = publication.payload if isinstance(publication.payload, dict) else {}
    problem = payload.get("problem")
    shifts = problem.get("shifts") if isinstance(problem, dict) else None
    declarations: dict[str, dict] = {}
    if isinstance(shifts, list):
        for item in shifts:
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                declarations[item["id"]] = item
    return declarations


def _week_start(value: date) -> date:
    return value - timedelta(days=value.weekday())


def _required_skills(declaration: dict) -> set[str]:
    raw = declaration.get("required_skills")
    if not isinstance(raw, list):
        return set()
    return {str(item) for item in raw if isinstance(item, str) and item}


async def load_unavailable(
    session: AsyncSession, employee_ids: set[str], start: date, end: date
) -> dict[str, list[Availability]]:
    if not employee_ids:
        return {}
    rows = (
        await session.scalars(
            select(Availability).where(
                Availability.employee_id.in_(employee_ids),
                Availability.kind == "unavailable",
                Availability.status == "active",
                Availability.start_date <= end,
                Availability.end_date >= start,
            )
        )
    ).all()
    grouped: dict[str, list[Availability]] = defaultdict(list)
    for row in rows:
        grouped[row.employee_id].append(row)
    return grouped


def validate_change(
    *,
    publication: Publication,
    assignments: list[Assignment],
    employees: dict[str, Employee],
    unavailable: dict[str, list[Availability]],
    remove: list[tuple[str, date, str]],
    add: list[tuple[str, date, str]],
) -> list[dict]:
    """Return every hard-rule violation for moving ``remove`` out and ``add`` in."""
    declarations = shift_declarations(publication)
    existing = {(row.employee_id, row.date, row.shift_id): row for row in assignments}
    removed_keys = set(remove)
    violations: list[dict] = []

    for employee_id, day, shift_id in remove:
        row = existing.get((employee_id, day, shift_id))
        if row is None:
            violations.append(
                violation(
                    "assignment_missing",
                    f"{_employee_label(employees.get(employee_id), employee_id)} "
                    f"{day.isoformat()} 没有 {shift_id} 班次",
                )
            )
            continue
        if row.locked:
            violations.append(
                violation("assignment_locked", f"{day.isoformat()} 的 {shift_id} 班次已锁定")
            )

    remaining = [
        row
        for row in assignments
        if (row.employee_id, row.date, row.shift_id) not in removed_keys
    ]
    occupied = {(row.employee_id, row.date) for row in remaining}

    for employee_id, day, shift_id in add:
        declaration = declarations.get(shift_id)
        if declaration is None:
            violations.append(
                violation("shift_not_found", f"班次 {shift_id} 不在当前发布版本中")
            )
            continue
        employee = employees.get(employee_id)
        if employee is None:
            violations.append(violation("assignment_missing", f"员工 {employee_id} 不存在"))
            continue
        if not employee.active:
            violations.append(
                violation("inactive_employee", f"{_employee_label(employee, employee_id)} 已停用")
            )
        if (employee_id, day) in occupied:
            violations.append(
                violation(
                    "same_day_conflict",
                    f"{_employee_label(employee, employee_id)} 当天已有其它班次",
                )
            )
        missing_skills = _required_skills(declaration) - set(employee.skills or [])
        if missing_skills:
            violations.append(
                violation(
                    "skill_mismatch",
                    f"{_employee_label(employee, employee_id)} 缺少技能："
                    f"{'、'.join(sorted(missing_skills))}",
                )
            )
        for row in unavailable.get(employee_id, []):
            if row.start_date <= day <= row.end_date:
                violations.append(
                    violation(
                        "unavailable",
                        f"{_employee_label(employee, employee_id)} 当天不可用",
                    )
                )
                break
        occupied.add((employee_id, day))

    if not violations:
        violations.extend(
            _weekly_hours_violations(
                declarations=declarations,
                remaining=remaining,
                employees=employees,
                add=add,
            )
        )
    return violations


def _weekly_hours_violations(
    *,
    declarations: dict[str, dict],
    remaining: list[Assignment],
    employees: dict[str, Employee],
    add: list[tuple[str, date, str]],
) -> list[dict]:
    affected = {employee_id for employee_id, _, _ in add}
    if not affected:
        return []
    totals: dict[tuple[str, date], float] = defaultdict(float)
    for row in remaining:
        if row.employee_id in affected:
            key = (row.employee_id, _week_start(row.date))
            totals[key] += shift_hours(row.start_time, row.end_time)
    for employee_id, day, shift_id in add:
        declaration = declarations.get(shift_id)
        if declaration is None:
            continue
        key = (employee_id, _week_start(day))
        totals[key] += shift_hours(
            str(declaration.get("start", "")), str(declaration.get("end", ""))
        )

    violations: list[dict] = []
    for (employee_id, _week), hours in totals.items():
        employee = employees.get(employee_id)
        if employee is None:
            continue
        limit = float(employee.max_weekly_hours)
        if round(hours, 2) > limit:
            violations.append(
                violation(
                    "weekly_hours_exceeded",
                    f"{_employee_label(employee, employee_id)} 调整后当周 "
                    f"{round(hours, 2)}h 超过上限 {limit}h",
                )
            )
    return violations
