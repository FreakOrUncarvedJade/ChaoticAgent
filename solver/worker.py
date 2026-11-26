import asyncio
import contextlib
import logging
import threading
from datetime import date

from sqlalchemy.ext.asyncio import AsyncSession

from common.config import get_settings
from common.jobs import (
    TERMINAL,
    cancel_requested,
    claim_job,
    fail_job,
    finish_job,
    get_job,
    mark_cancelled,
    mark_timeout,
    pending_job_ids,
    requeue_job,
    set_progress,
)
from constraints.dsl.models import ScheduleProblem
from solver.model import Assignment
from solver.objective import ObjectiveWeights
from solver.solve import solve

logger = logging.getLogger(__name__)

SUPPORTED_KINDS = frozenset({"solve"})
CANCEL_POLL_INTERVAL_S = 0.5
SOLVER_ERROR_MESSAGE = "求解执行异常"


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
    """轮询取消标记；发现后置位线程安全的 stop，供 CP-SAT 回调中断搜索。

    取消只置位不 cancel watcher：watcher 与主协程共用同一个 session，取消进行中的查询
    会让连接进入 invalid transaction，污染随后的 fail/finish 写入。solve 结束后主协程
    置位 done 并 await 本协程，保证 DB 访问严格串行。
    """
    while not stop.is_set():
        try:
            requested = await cancel_requested(session, job_id)
        except Exception:
            logger.exception("cancel watcher poll failed job_id=%s", job_id)
            requested = False
        if requested:
            stop.set()
            return
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(done.wait(), timeout=CANCEL_POLL_INTERVAL_S)


async def _execute(session: AsyncSession, job_id: str, payload: dict) -> None:
    if await cancel_requested(session, job_id):
        await mark_cancelled(session, job_id)
        return

    max_time = get_settings().solver_max_time_s
    time_limit = min(float(payload.get("time_limit_s") or max_time), max_time)
    await set_progress(session, job_id, 10, "构建模型")
    problem = ScheduleProblem.model_validate(payload["problem"])
    locked = _parse_locked(payload.get("locked") or [])
    reference = _parse_locked(payload.get("reference") or [])
    weights = ObjectiveWeights.model_validate(payload["weights"]) if payload.get("weights") else None
    symmetry_breaking = bool(payload.get("symmetry_breaking") or False)

    if await cancel_requested(session, job_id):
        await mark_cancelled(session, job_id)
        return
    await set_progress(session, job_id, 30, "求解中")

    # CP-SAT 在子线程里跑，不能直接 await 数据库；用线程安全 Event 传递取消信号。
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
            reference=reference,
            symmetry_breaking=symmetry_breaking,
        )
    finally:
        stop.set()
        done.set()
        await watcher

    if result.status == "cancelled" or await cancel_requested(session, job_id):
        await mark_cancelled(session, job_id)
        logger.info("solve job cancelled job_id=%s", job_id)
        return
    if result.status == "infeasible":
        await fail_job(session, job_id, "infeasible", result.message, {"status": "infeasible"})
        logger.info("solve job infeasible job_id=%s", job_id)
        return
    if result.status == "timeout":
        await mark_timeout(session, job_id)
        logger.info("solve job timeout job_id=%s", job_id)
        return

    await set_progress(session, job_id, 90, "复核解")
    await finish_job(session, job_id, result.as_dict())


async def run_solve_job(session: AsyncSession, job_id: str) -> bool:
    """认领并执行一个求解任务；返回是否真正认领成功。"""
    job = await claim_job(session, job_id)
    if job is None:
        return False
    logger.info("solve job started job_id=%s", job_id)
    try:
        await _execute(session, job_id, job.payload)
    except asyncio.CancelledError:
        # 服务关停：把任务退回队列而不是永久停在 running；用户已请求取消或任务已落终态
        # （取消/完成与关停竞态）时不再 requeue，避免把终态回退成 pending 或吞掉取消。
        current = await get_job(session, job_id)
        if current.status in {s.value for s in TERMINAL}:
            pass
        elif current.cancel_requested:
            await mark_cancelled(session, job_id)
        else:
            await requeue_job(session, job_id)
        raise
    except Exception as exc:
        # 不把异常文本回显给调用方，避免泄露 DSN、路径等内部细节；traceback 仅入日志。
        logger.exception("solve job failed job_id=%s error_type=%s", job_id, type(exc).__name__)
        await fail_job(session, job_id, "solver_error", SOLVER_ERROR_MESSAGE, {"type": type(exc).__name__})
    logger.info("solve job finished job_id=%s", job_id)
    return True


async def run_once(session: AsyncSession, kind: str = "solve") -> bool:
    if kind not in SUPPORTED_KINDS:
        raise ValueError(f"不支持的任务类型: {kind}")
    ids = await pending_job_ids(session, kind, limit=1)
    if not ids:
        return False
    return await run_solve_job(session, ids[0])


async def worker_loop(kind: str = "solve", poll_interval: float = 0.5) -> None:
    from common.db import get_session as _dep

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
            logger.exception("solve worker poll failed kind=%s", kind)
        if not processed:
            await asyncio.sleep(poll_interval)
