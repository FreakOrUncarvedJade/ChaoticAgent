import asyncio
import logging
from datetime import date, timedelta

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from common.config import get_settings
from common.db import get_session
from common.errors import SsaError
from common.ids import new_id
from common.models import AutoScheduleRun
from orchestrator.workforce_client import fetch_auto_schedule_teams

logger = logging.getLogger(__name__)

DEFAULT_LEAD_DAYS = 3


def plan_next_period(
    last_start: date, days: int, lead_days: int, today: date
) -> date | None:
    """到触发窗口（today >= 下周期开始日 - lead_days）时返回下一周期开始日。"""
    next_start = last_start + timedelta(days=days)
    if today < next_start - timedelta(days=lead_days):
        return None
    return next_start


def build_problem(problem: dict, start: date, days: int) -> dict:
    """复用上一周期的问题定义（班次/约束），仅替换排班区间。"""
    updated = dict(problem)
    horizon = dict(updated.get("horizon") or {})
    horizon["start"] = start.isoformat()
    horizon["days"] = days
    updated["horizon"] = horizon
    return updated


async def sync_team(
    session: AsyncSession,
    team: dict,
    today: date,
    *,
    starter=None,
) -> dict | None:
    """为单个团队创建下一周期会话；未到期或已创建过则返回 None。"""
    last = team.get("last_publication")
    if not last:
        logger.info(
            "autoschedule skip team=%s reason=no_published_publication", team.get("team_id")
        )
        return None
    last_start = date.fromisoformat(last["period_start"])
    days = int(last["days"])
    lead_days = int(team.get("schedule_lead_days") or DEFAULT_LEAD_DAYS)
    start = plan_next_period(last_start, days, lead_days, today)
    if start is None:
        return None
    existing = await session.scalar(
        select(AutoScheduleRun).where(
            AutoScheduleRun.team_id == team["team_id"],
            AutoScheduleRun.period_start == start,
        )
    )
    if existing is not None:
        return None

    run_id = new_id("asr_")
    session.add(
        AutoScheduleRun(
            id=run_id,
            team_id=team["team_id"],
            period_start=start,
            days=days,
            status="creating",
        )
    )
    try:
        await session.commit()
    except IntegrityError:
        # 并发扫描撞上唯一约束：视为已有人处理，不重复建会话。
        await session.rollback()
        return None

    from orchestrator.service import StartIn

    body = StartIn(
        requirement_text=f"自动排班：{team.get('name') or team['team_id']} {start.isoformat()}",
        team_id=team["team_id"],
        problem=build_problem(last.get("problem") or {}, start, days),
        problem_confirmed=True,
        # 同一团队固定计划标识，自动累积上一周期已发布班表的公平历史。
        plan_id=f"auto_{team['team_id']}",
    )
    if starter is None:
        from orchestrator.service import start_session

        starter = start_session
    try:
        result = await starter(body, session)
    except SsaError as exc:
        await session.rollback()
        await _mark_run(session, run_id, status="failed", message=f"{exc.code}: {exc.message}")
        logger.warning(
            "autoschedule failed team=%s period=%s error=%s",
            team["team_id"],
            start.isoformat(),
            exc.code,
        )
        return {"team_id": team["team_id"], "period_start": start.isoformat(), "status": "failed"}

    session_id = result.get("session_id")
    await _mark_run(session, run_id, status="created", session_id=session_id)
    logger.info(
        "autoschedule created team=%s period=%s session=%s",
        team["team_id"],
        start.isoformat(),
        session_id,
    )
    return {
        "team_id": team["team_id"],
        "period_start": start.isoformat(),
        "status": "created",
        "session_id": session_id,
    }


async def _mark_run(
    session: AsyncSession, run_id: str, *, status: str, session_id: str | None = None, message: str = ""
) -> None:
    values: dict = {"status": status, "message": message[:300] if message else None}
    if session_id:
        values["session_id"] = session_id
    await session.execute(
        update(AutoScheduleRun).where(AutoScheduleRun.id == run_id).values(**values)
    )
    await session.commit()


async def run_once(*, today: date | None = None, loader=None) -> list[dict]:
    """扫描一轮；单个团队失败只回滚该团队，不中断整轮。"""
    today = today or date.today()
    try:
        teams = await (loader or fetch_auto_schedule_teams)()
    except SsaError as exc:
        logger.warning("autoschedule scan skipped error=%s", exc.code)
        return []
    results: list[dict] = []
    async for session in get_session():
        for team in teams:
            try:
                result = await sync_team(session, team, today)
            except Exception:
                await session.rollback()
                logger.exception("autoschedule team=%s failed", team.get("team_id"))
                continue
            if result is not None:
                results.append(result)
    return results


async def autoschedule_loop() -> None:
    settings = get_settings()
    while True:
        try:
            await run_once()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("autoschedule iteration failed")
        await asyncio.sleep(max(settings.autoschedule_interval_s, 5.0))