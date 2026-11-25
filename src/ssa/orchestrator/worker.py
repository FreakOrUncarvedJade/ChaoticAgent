import asyncio
import logging

from sqlalchemy.ext.asyncio import AsyncSession

from ssa.common.config import get_settings
from ssa.common.db import init_db, make_engine, make_sessionmaker
from ssa.common.errors import InfeasibleError, NotFoundError, SsaError
from ssa.common.jobs import (
    TERMINAL,
    cancel_requested,
    claim_job,
    fail_job,
    finish_job,
    get_job,
    mark_cancelled,
    mark_waiting_human,
    pending_job_ids,
    requeue_job,
)
from ssa.common.models import ScheduleSession
from ssa.orchestrator.audit import AuditRepo
from ssa.orchestrator.pipeline import Deps, build_graph

logger = logging.getLogger(__name__)

JOB_KIND = "orchestrate"
IDLE_POLL_INTERVAL_S = 0.5


async def _save_session(
    session: AsyncSession,
    session_id: str,
    *,
    stage: str,
    job_id: str,
    gate: dict | None,
) -> None:
    record = await session.get(ScheduleSession, session_id)
    if record is None:
        raise NotFoundError("会话不存在", details={"session_id": session_id})
    record.stage = stage
    record.latest_job_id = job_id
    record.pending_gate = gate
    await session.commit()


async def _cancel_if_requested(session: AsyncSession, job_id: str) -> bool:
    if await cancel_requested(session, job_id):
        await mark_cancelled(session, job_id)
        return True
    return False


async def run_orchestration_job(session: AsyncSession, job_id: str, deps: Deps) -> None:
    job = await claim_job(session, job_id)
    if job is None:
        return
    # 每个任务绑定当前 session 的审计仓库，publish 节点据此写入不可变版本。
    deps.audit = AuditRepo(session)
    if deps.graph is None:
        deps.graph = build_graph(deps)
    graph = deps.graph
    config = {"configurable": {"thread_id": job.payload["session_id"]}}
    try:
        if job.payload.get("resume") is not None:
            from langgraph.types import Command

            result = await graph.ainvoke(Command(resume=job.payload["resume"]), config)
        else:
            result = await graph.ainvoke(job.payload["state"], config)
    except asyncio.CancelledError:
        # 服务关停：已落终态则不动；用户已请求取消则记为取消；否则退回队列等待重启。
        current = await get_job(session, job_id)
        if current.status in {s.value for s in TERMINAL}:
            pass
        elif current.cancel_requested:
            await mark_cancelled(session, job_id)
        else:
            await requeue_job(session, job_id)
        raise
    except InfeasibleError as exc:
        if await _cancel_if_requested(session, job_id):
            return
        await fail_job(session, job_id, "infeasible", exc.message, exc.details)
        return
    except SsaError as exc:
        if await _cancel_if_requested(session, job_id):
            return
        await fail_job(session, job_id, exc.code, exc.message, exc.details)
        return
    except Exception as exc:
        if await _cancel_if_requested(session, job_id):
            return
        # 不把异常文本回显给调用方，避免泄露 DSN、路径等内部细节；traceback 仅入日志。
        logger.exception("orchestration job failed job_id=%s error_type=%s", job_id, type(exc).__name__)
        await fail_job(session, job_id, "internal_error", "编排执行异常", {"type": type(exc).__name__})
        return

    if await _cancel_if_requested(session, job_id):
        return

    session_id = result["session_id"]
    interrupts = result.get("__interrupt__") or []
    if interrupts:
        gate = interrupts[0].value
        await mark_waiting_human(session, job_id, f"等待{gate['gate']}审核")
        await _save_session(session, session_id, stage=result.get("stage", ""), job_id=job_id, gate=gate)
        return
    await finish_job(
        session,
        job_id,
        {"status": "published", "version": result.get("published_version"), "stage": result.get("stage")},
    )
    await _save_session(session, session_id, stage=result.get("stage", ""), job_id=job_id, gate=None)


async def run_once(session: AsyncSession, deps: Deps) -> bool:
    ids = await pending_job_ids(session, JOB_KIND, limit=1)
    if not ids:
        return False
    await run_orchestration_job(session, ids[0], deps)
    return True


async def worker_loop(deps: Deps) -> None:
    settings = get_settings()
    engine = make_engine(settings.database_url)
    maker = make_sessionmaker(engine)
    try:
        await init_db(engine)
        while True:
            processed = False
            try:
                async with maker() as session:
                    processed = await run_once(session, deps)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("orchestration worker poll failed")
            if not processed:
                await asyncio.sleep(IDLE_POLL_INTERVAL_S)
    finally:
        await engine.dispose()
