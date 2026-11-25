import asyncio
import contextlib
import logging
import threading
from datetime import date

from sqlalchemy.ext.asyncio import AsyncSession

from ssa.common.jobs import (
    cancel_requested,
    claim_job,
    fail_job,
    finish_job,
    mark_cancelled,
    mark_timeout,
    pending_job_ids,
    set_progress,
)
from ssa.constraints.dsl.models import ScheduleProblem
from ssa.solver.model import Assignment
from ssa.solver.objective import ObjectiveWeights
from ssa.solver.solve import solve

logger = logging.getLogger(__name__)

SUPPORTED_KINDS = frozenset({"solve"})
CANCEL_POLL_INTERVAL_S = 0.5


def _parse_locked(items: list[dict]) -> list[Assignment]:
    # Assignment 是 dataclass，payload 经 JSON 规范化后日期为字符串，需显式还原。
    return [
        Assignment(
            employee_id=str(item["employee_id"]),
            date=date.fromisoformat(str(item["date"])),
            shift_id=str(item["shift_id"]),
        )
        for item in items
    ]


async def _watch_cancel(
    session: AsyncSession, job_id: str, stop: threading.Event, done: asyncio.Event
) -> None:
    while not stop.is_set():
        if await cancel_requested(session, job_id):
            stop.set()
            return
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(done.wait(), timeout=CANCEL_POLL_INTERVAL_S)


async def _execute(session: AsyncSession, job_id: str, payload: dict) -> None:
    if await cancel_requested(session, job_id):
        await mark_cancelled(session, job_id)
        return

    time_limit = float(payload.get("time_limit_s") or 30.0)
    await set_progress(session, job_id, 10, "构建模型")
    problem = ScheduleProblem.model_validate(payload["problem"])
    locked = _parse_locked(payload.get("locked") or [])
    weights = ObjectiveWeights.model_validate(payload["weights"]) if payload.get("weights") else None

    if await cancel_requested(session, job_id):
        await mark_cancelled(session, job_id)
        return
    await set_progress(session, job_id, 30, "求解中")

    # CP-SAT 在子线程里跑，不能直接 await 数据库；用线程安全 Event 传递取消信号。
    # watcher 与主协程共用同一个 session，收尾时只置位不 cancel：取消正在执行的查询会让
    # 连接进入 invalid transaction，污染后续 fail_job/finish_job 的写入。
    stop = threading.Event()
    done = asyncio.Event()
    watcher = asyncio.create_task(_watch_cancel(session, job_id, stop, done))
    try:
        result = await asyncio.to_thread(
            solve,
            problem,
            time_limit_s=time_limit,
            locked=locked,
            weights=weights,
            cancel_check=stop.is_set,
        )
    finally:
        stop.set()
        done.set()
        await watcher

    if result.status == "cancelled" or await cancel_requested(session, job_id):
        await mark_cancelled(session, job_id)
        return
    if result.status == "infeasible":
        await fail_job(session, job_id, "infeasible", result.message, {"status": "infeasible"})
        return
    if result.status == "timeout":
        await mark_timeout(session, job_id)
        return

    await set_progress(session, job_id, 90, "复核解")
    await finish_job(session, job_id, result.as_dict())


async def run_solve_job(session: AsyncSession, job_id: str) -> None:
    job = await claim_job(session, job_id)
    if job is None:
        return
    try:
        await _execute(session, job_id, job.payload)
    except Exception as exc:
        logger.exception("求解任务执行失败: job_id=%s", job_id)
        await fail_job(session, job_id, "solver_error", str(exc))


async def run_once(session: AsyncSession, kind: str = "solve") -> bool:
    if kind not in SUPPORTED_KINDS:
        raise ValueError(f"不支持的任务类型: {kind}")
    ids = await pending_job_ids(session, kind, limit=1)
    if not ids:
        return False
    await run_solve_job(session, ids[0])
    return True


async def worker_loop(kind: str = "solve", poll_interval: float = 0.5) -> None:
    from ssa.common.db import get_session as _dep

    if kind not in SUPPORTED_KINDS:
        raise ValueError(f"不支持的任务类型: {kind}")

    while True:
        processed = False
        try:
            async for session in _dep():
                processed = await run_once(session, kind)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("求解 worker 轮询失败: kind=%s", kind)
        if not processed:
            await asyncio.sleep(poll_interval)
