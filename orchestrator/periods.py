"""计划周期的登记与推进：自动从同计划上一周期的已发布排班取公平历史。

关联键是 ``plan_id`` + 排班周期（取 ``problem.horizon`` 的首尾日期，DSL 是唯一事实源）。
只有审核通过后真正发布（``published_version`` 非空）的周期才参与查找；
上一周期的累计值 = 其 ``history_used`` + 该周期排班计数，写入 ``history_next`` 供下一期读取。
"""

from collections import defaultdict
from collections.abc import Iterable
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from common.errors import ConflictError
from common.models import SchedulePeriod, utcnow
from constraints.dsl.models import ScheduleProblem
from solver.model import is_night_shift
from solver.objective import fairness_metric


def period_bounds(problem: ScheduleProblem) -> tuple[date, date]:
    dates = problem.dates()
    return dates[0], dates[-1]


def count_by_metric(problem: ScheduleProblem, assignments: Iterable[dict], metric: str) -> dict[str, int]:
    """按当前公平口径统计一份排班：night 看班次开始时间，weekend 看排班日期。"""
    shifts = {s.id: s for s in problem.shifts}
    counts: dict[str, int] = defaultdict(int)
    for item in assignments:
        shift = shifts.get(str(item.get("shift_id")))
        if shift is None:
            continue
        if metric == "weekend_shift_variance":
            if date.fromisoformat(str(item["date"])).weekday() >= 5:
                counts[str(item["employee_id"])] += 1
        elif is_night_shift(shift):
            counts[str(item["employee_id"])] += 1
    return dict(counts)


async def previous_history(session: AsyncSession, plan_id: str, before: date) -> tuple[dict[str, int], dict]:
    """同计划、早于本期起始日、最近一次已发布周期的累计计数与溯源信息。"""
    row = await session.scalar(
        select(SchedulePeriod)
        .where(
            SchedulePeriod.plan_id == plan_id,
            SchedulePeriod.published_version.is_not(None),
            SchedulePeriod.period_end < before,
        )
        .order_by(SchedulePeriod.period_end.desc())
        .limit(1)
    )
    if row is None:
        return {}, {"mode": "auto", "plan_id": plan_id, "reason": "no_previous_period"}
    history = {str(k): int(v) for k, v in (row.history_next or {}).items()}
    return history, {
        "mode": "auto",
        "plan_id": plan_id,
        "previous_session_id": row.session_id,
        "previous_period": [row.period_start.isoformat(), row.period_end.isoformat()],
        "previous_version": row.published_version,
        "employees": len(history),
    }


def register_period(
    session: AsyncSession,
    *,
    plan_id: str,
    problem: ScheduleProblem,
    session_id: str,
    history_used: dict[str, int],
    source: dict,
) -> SchedulePeriod:
    """登记本期周期；同计划同周期的重复登记由 ``ensure_available`` 与主键共同拦截。"""
    start, end = period_bounds(problem)
    row = SchedulePeriod(
        id=f"{plan_id}:{start.isoformat()}",
        plan_id=plan_id,
        period_start=start,
        period_end=end,
        session_id=session_id,
        history_used=dict(history_used),
        source=dict(source),
    )
    session.add(row)
    return row


async def ensure_available(session: AsyncSession, plan_id: str, start: date) -> None:
    """同计划同周期只允许一个会话；并发下由主键冲突兜底。"""
    if await session.get(SchedulePeriod, f"{plan_id}:{start.isoformat()}") is not None:
        raise ConflictError(
            "该计划的本周期已存在会话，不能重复创建",
            details={"plan_id": plan_id, "period_start": start.isoformat()},
        )


async def advance_after_publish(
    session: AsyncSession,
    session_id: str,
    problem: dict | ScheduleProblem,
    solution: dict,
    version: int,
) -> None:
    """发布成功后推进周期：记录发布版本，并把累计计数滚入 ``history_next``。"""
    row = await session.scalar(select(SchedulePeriod).where(SchedulePeriod.session_id == session_id))
    if row is None:
        # 未带 plan_id 的会话不参与跨周期累积（行为与旧版一致）
        return
    parsed = problem if isinstance(problem, ScheduleProblem) else ScheduleProblem.model_validate(problem)
    counts = count_by_metric(parsed, solution.get("assignments") or [], fairness_metric(parsed))
    merged: dict[str, int] = defaultdict(int)
    for eid, value in (row.history_used or {}).items():
        merged[str(eid)] += int(value)
    for eid, value in counts.items():
        merged[eid] += value
    row.history_next = {eid: value for eid, value in merged.items() if value > 0}
    row.published_version = version
    row.published_at = utcnow()
    await session.commit()
