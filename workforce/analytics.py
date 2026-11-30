"""Human cost and coverage analytics for published schedules.

Single source of truth for hour parsing, cost accumulation and missing-rate
detection. Both the operations summary and the publication analytics endpoint
call these helpers instead of duplicating the arithmetic.
"""

import logging
from collections import Counter
from collections.abc import Iterable
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from common.metrics import gini
from workforce.models import Assignment, Employee, Publication

logger = logging.getLogger(__name__)

DAY_MINUTES = 24 * 60
INVALID_SHIFT_DECLARATION = "(shifts)"


class InvalidShiftTime(ValueError):
    """An assignment start/end value is not a valid HH:MM pair."""


def _minutes(value: str) -> int:
    """Mirror ``constraints.dsl.models.parse_hhmm`` so we never reject a valid publication."""
    if not isinstance(value, str):
        raise InvalidShiftTime(str(value))
    parts = value.split(":")
    if len(parts) != 2 or not all(
        part.isascii() and part.isdigit() for part in parts
    ):
        raise InvalidShiftTime(str(value))
    hour, minute = int(parts[0]), int(parts[1])
    if hour > 23 or minute > 59:
        raise InvalidShiftTime(str(value))
    return hour * 60 + minute


def shift_hours(start: str, end: str) -> float:
    """Shift duration in hours; ``end <= start`` means it crosses midnight."""
    minutes = _minutes(end) - _minutes(start)
    if minutes <= 0:
        minutes += DAY_MINUTES
    return round(minutes / 60, 2)


def _employee_row(employee: Employee | None, employee_id: str) -> dict:
    return {
        "employee_id": employee_id,
        "employee_no": employee.employee_no if employee is not None else "",
        "employee_name": employee.display_name if employee is not None else employee_id,
    }


async def employees_by_id(
    session: AsyncSession, employee_ids: set[str]
) -> dict[str, Employee]:
    if not employee_ids:
        return {}
    rows = (
        await session.scalars(select(Employee).where(Employee.id.in_(employee_ids)))
    ).all()
    return {row.id: row for row in rows}


def fairness_summary(
    assignments: Iterable[Assignment], employees: dict[str, Employee]
) -> dict:
    """Team-wide workload fairness for a published schedule.

    Every employee in the team is included, so unassigned staff count as zero
    hours and pull the gini up instead of disappearing from the sample.
    """
    rows: dict[str, dict] = {
        employee_id: {
            **_employee_row(employee, employee_id),
            "hours": 0.0,
            "shifts": 0,
            "night_shifts": 0,
            "weekend_shifts": 0,
        }
        for employee_id, employee in employees.items()
    }
    for item in assignments:
        row = rows.get(item.employee_id)
        if row is None:
            row = rows[item.employee_id] = {
                **_employee_row(None, item.employee_id),
                "hours": 0.0,
                "shifts": 0,
                "night_shifts": 0,
                "weekend_shifts": 0,
            }
        row["hours"] = round(row["hours"] + shift_hours(item.start_time, item.end_time), 2)
        row["shifts"] += 1
        start = _minutes(item.start_time)
        if start >= 20 * 60 or start < 6 * 60:
            row["night_shifts"] += 1
        if item.date.weekday() >= 5:
            row["weekend_shifts"] += 1

    by_employee = sorted(
        rows.values(), key=lambda row: (-row["hours"], row["employee_no"], row["employee_id"])
    )
    return {
        "total_hours": round(sum(row["hours"] for row in by_employee), 2),
        "gini_hours": gini([row["hours"] for row in by_employee]),
        "gini_night": gini([float(row["night_shifts"]) for row in by_employee]),
        "gini_weekend": gini([float(row["weekend_shifts"]) for row in by_employee]),
        "by_employee": by_employee,
    }


def cost_summary(
    assignments: Iterable[Assignment], employees: dict[str, Employee]
) -> dict:
    """Aggregate hours and cost.

    Employees without a configured rate stay in ``by_employee`` with ``cost`` 0
    so every aggregation adds up, and are listed in ``missing_hourly_cost`` so
    the UI can warn instead of silently billing them as free.
    """
    by_employee: dict[str, dict] = {}
    by_date: dict[str, dict] = {}
    by_shift: dict[str, dict] = {}
    missing: dict[str, dict] = {}
    total_hours = 0.0
    total_cost = 0.0
    for item in assignments:
        hours = shift_hours(item.start_time, item.end_time)
        employee = employees.get(item.employee_id)
        rate = float(employee.hourly_cost) if employee is not None else 0.0
        configured = rate > 0
        cost = round(hours * rate, 2) if configured else 0.0

        employee_row = by_employee.setdefault(
            item.employee_id,
            {
                **_employee_row(employee, item.employee_id),
                "hours": 0.0,
                "hourly_cost": rate,
                "cost": 0.0,
            },
        )
        employee_row["hours"] = round(employee_row["hours"] + hours, 2)
        employee_row["cost"] = round(employee_row["cost"] + cost, 2)
        if not configured:
            missing.setdefault(item.employee_id, _employee_row(employee, item.employee_id))

        day_key = item.date.isoformat()
        date_row = by_date.setdefault(
            day_key, {"date": day_key, "hours": 0.0, "cost": 0.0}
        )
        date_row["hours"] = round(date_row["hours"] + hours, 2)
        date_row["cost"] = round(date_row["cost"] + cost, 2)

        shift_row = by_shift.setdefault(
            item.shift_id, {"shift_id": item.shift_id, "hours": 0.0, "cost": 0.0}
        )
        shift_row["hours"] = round(shift_row["hours"] + hours, 2)
        shift_row["cost"] = round(shift_row["cost"] + cost, 2)

        total_hours += hours
        total_cost += cost

    return {
        "total": round(total_cost, 2),
        "hours": round(total_hours, 2),
        "by_employee": sorted(
            by_employee.values(),
            key=lambda row: (-row["cost"], row["employee_no"], row["employee_id"]),
        ),
        "by_date": sorted(
            by_date.values(), key=lambda row: (-row["cost"], row["date"])
        ),
        "by_shift": sorted(
            by_shift.values(), key=lambda row: (-row["cost"], row["shift_id"])
        ),
        "missing_hourly_cost": sorted(
            missing.values(), key=lambda row: (row["employee_no"], row["employee_id"])
        ),
    }


def cost_totals(
    assignments: Iterable[Assignment], employees: dict[str, Employee]
) -> dict:
    """Compact cost payload for the operations summary; same numbers as the detail page."""
    summary = cost_summary(assignments, employees)
    return {
        "total": summary["total"],
        "hours": summary["hours"],
        "missing_hourly_cost_count": len(summary["missing_hourly_cost"]),
    }


def _is_interval_demand(payload: dict) -> bool:
    problem = payload.get("problem") if isinstance(payload, dict) else None
    if not isinstance(problem, dict):
        return False
    intervals = problem.get("demand_intervals")
    if isinstance(intervals, list) and intervals:
        return True
    constraints = problem.get("constraints")
    if not isinstance(constraints, list):
        return False
    for item in constraints:
        if not isinstance(item, dict) or item.get("type") != "coverage":
            continue
        params = item.get("params")
        if isinstance(params, dict) and params.get("source") == "interval_demand":
            return True
    return False


def _min_by_shift(payload: dict) -> dict[str, int]:
    """Per-shift headcount floors declared by coverage constraints.

    Mirrors ``ScheduleProblem.effective_demand``: the solver and verifier enforce
    ``max(demand, min_by_shift)``, so the dashboard must use the same number.
    """
    problem = payload.get("problem") if isinstance(payload, dict) else None
    constraints = problem.get("constraints") if isinstance(problem, dict) else None
    if not isinstance(constraints, list):
        return {}
    minimums: dict[str, int] = {}
    for item in constraints:
        if not isinstance(item, dict) or item.get("type") != "coverage":
            continue
        params = item.get("params")
        if not isinstance(params, dict):
            continue
        raw = params.get("min_by_shift")
        if not isinstance(raw, dict):
            continue
        for shift_id, count in raw.items():
            if isinstance(count, bool) or not isinstance(count, int) or count <= 0:
                continue
            key = str(shift_id)
            minimums[key] = max(minimums.get(key, 0), count)
    return minimums


def _parse_shifts(raw: object) -> tuple[list[dict], list[str]]:
    if not isinstance(raw, list):
        return [], [INVALID_SHIFT_DECLARATION]
    shifts: list[dict] = []
    invalid: list[str] = []
    for index, item in enumerate(raw):
        label = f"shifts[{index}]"
        if not isinstance(item, dict):
            invalid.append(label)
            continue
        shift_id = item.get("id")
        if not isinstance(shift_id, str) or not shift_id:
            invalid.append(label)
            continue
        demand = item.get("demand", 1)
        if isinstance(demand, bool) or not isinstance(demand, int) or demand < 0:
            invalid.append(shift_id)
            continue
        raw_by_weekday = item.get("demand_by_weekday")
        by_weekday: dict[int, int] | None = None
        if raw_by_weekday is not None:
            if not isinstance(raw_by_weekday, dict):
                invalid.append(shift_id)
                continue
            by_weekday = {}
            usable = True
            for key, value in raw_by_weekday.items():
                if isinstance(key, bool) or isinstance(value, bool):
                    usable = False
                    break
                try:
                    weekday = int(key)
                except (TypeError, ValueError):
                    usable = False
                    break
                if weekday < 0 or weekday > 6 or not isinstance(value, int) or value < 0:
                    usable = False
                    break
                by_weekday[weekday] = value
            if not usable:
                invalid.append(shift_id)
                continue
        shifts.append(
            {"id": shift_id, "demand": demand, "demand_by_weekday": by_weekday}
        )
    return shifts, invalid


def _demand_for(shift: dict, day: date) -> int:
    by_weekday = shift["demand_by_weekday"]
    if by_weekday and day.weekday() in by_weekday:
        return by_weekday[day.weekday()]
    return shift["demand"]


def _overtime_warnings(
    publication: Publication,
    assignments: list[Assignment],
    employees: dict[str, Employee],
) -> list[dict]:
    period_end = publication.period_start + timedelta(days=publication.days - 1)
    buckets: dict[tuple[str, date], float] = {}
    for item in assignments:
        # Week attribution follows the assignment date; a Sunday night shift that
        # runs past midnight is still counted in Sunday's week (accepted simplification).
        week_start = item.date - timedelta(days=item.date.weekday())
        # Only judge weeks fully covered by the period; a truncated week is not a valid signal.
        if week_start < publication.period_start or (
            week_start + timedelta(days=6) > period_end
        ):
            continue
        key = (item.employee_id, week_start)
        buckets[key] = round(
            buckets.get(key, 0.0) + shift_hours(item.start_time, item.end_time), 2
        )
    warnings: list[dict] = []
    for (employee_id, week_start), hours in buckets.items():
        employee = employees.get(employee_id)
        if employee is None:
            logger.warning(
                "employee %s is missing from the directory; skipping overtime check",
                employee_id,
            )
            continue
        limit = float(employee.max_weekly_hours)
        if hours <= limit:
            continue
        warnings.append(
            {
                **_employee_row(employee, employee_id),
                "week_start": week_start.isoformat(),
                "hours": hours,
                "max_weekly_hours": limit,
            }
        )
    warnings.sort(
        key=lambda row: (row["week_start"], row["employee_no"], row["employee_id"])
    )
    return warnings


def coverage_summary(
    publication: Publication,
    assignments: Iterable[Assignment],
    employees: dict[str, Employee],
) -> dict:
    rows = list(assignments)
    payload = publication.payload if isinstance(publication.payload, dict) else {}
    problem = payload.get("problem")
    raw_shifts = problem.get("shifts") if isinstance(problem, dict) else None
    shifts, unconfigured = _parse_shifts(raw_shifts)
    overtime = _overtime_warnings(publication, rows, employees)
    if _is_interval_demand(payload):
        # Shift-level demand is meaningless when the solver worked on interval demand.
        return {
            "basis": "interval_demand",
            "items": [],
            "total_gap": 0,
            "unconfigured_shifts": [],
            "overtime_warnings": overtime,
        }

    assigned_counts = Counter((item.date, item.shift_id) for item in rows)
    minimums = _min_by_shift(payload)
    items: list[dict] = []
    for offset in range(publication.days):
        day = publication.period_start + timedelta(days=offset)
        for shift in shifts:
            demand = max(_demand_for(shift, day), minimums.get(shift["id"], 0))
            assigned = assigned_counts.get((day, shift["id"]), 0)
            items.append(
                {
                    "date": day.isoformat(),
                    "shift_id": shift["id"],
                    "demand": demand,
                    "assigned": assigned,
                    "gap": demand - assigned,
                }
            )
    items.sort(key=lambda row: (row["date"], row["shift_id"]))
    return {
        "basis": "shift_demand",
        "items": items,
        "total_gap": sum(max(0, row["gap"]) for row in items),
        "unconfigured_shifts": unconfigured,
        "overtime_warnings": overtime,
    }
