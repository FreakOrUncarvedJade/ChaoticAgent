import asyncio
import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from common.db import get_session
from common.errors import InfeasibleError, NotFoundError, SsaError
from common.jobs import (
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
from common.models import ScheduleSession
from common.trace import trace_context, trace_span
from orchestrator.audit import AuditRepo
from orchestrator.pipeline import Deps, build_graph
from orchestrator.session_events import record_session_event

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
    await record_session_event(session, session_id)


async def _cancel_if_requested(session: AsyncSession, job_id: str, session_id: str) -> bool:
    if await cancel_requested(session, job_id):
        await mark_cancelled(session, job_id)
        await record_session_event(session, session_id)
        return True
    return False


async def _invoke_graph(
    graph: Any,
    payload: Any,
    config: dict,
    *,
    session_id: str,
    job_id: str,
    gate: str | None,
    resumed: bool,
) -> dict:
    """把一次编排调用包进 trace 上下文，节点与 LLM span 共享同一 trace_id。"""
    with trace_context(service="orchestrator", session_id=session_id, thread_id=session_id, request_id=job_id):
        async with trace_span(
            "job.orchestrate", kind="job", attrs={"gate": gate or "", "resumed": resumed}
        ):
            return await graph.ainvoke(payload, config)


async def run_orchestration_job(session: AsyncSession, job_id: str, deps: Deps) -> None:
    job = await claim_job(session, job_id)
    if job is None:
        return
    session_id = job.payload["session_id"]
    await record_session_event(session, session_id)
    # 审计写入依赖 deps.audit（AuditAdapter，每次 publish 新开 session），worker 不再覆盖。
    if deps.graph is None:
        deps.graph = build_graph(deps)
    initial_state = job.payload.get("state")
    resume = job.payload.get("resume")
    gate = job.payload.get("gate")
    if resume is not None and resume.get("review_id"):
        # 审核意见必须留痕；review_id 为主键，重复提交不会重复写审计。
        await AuditRepo(session).record_review(
            session_id=session_id,
            gate=gate or "",
            decision=resume.get("decision", ""),
            comment=resume.get("comment"),
            actor=resume.get("actor", "admin"),
            review_id=resume["review_id"],
        )
    graph = deps.graph
    config = {"configurable": {"thread_id": session_id}}
    try:
        if resume is not None:
            from langgraph.types import Command

            result = await _invoke_graph(
                graph,
                Command(resume=resume),
                config,
                session_id=session_id,
                job_id=job_id,
                gate=gate,
                resumed=True,
            )
        else:
            result = await _invoke_graph(
                graph,
                initial_state,
                config,
                session_id=session_id,
                job_id=job_id,
                gate=gate,
                resumed=False,
            )
    except asyncio.CancelledError:
        # 服务关停：已落终态则不动；用户已请求取消则记为取消；否则退回队列等待重启。
        current = await get_job(session, job_id)
        if current.status in {s.value for s in TERMINAL}:
            pass
        elif current.cancel_requested:
            await mark_cancelled(session, job_id)
            await record_session_event(session, session_id)
        else:
            await requeue_job(session, job_id)
            await record_session_event(session, session_id)
        raise
    except InfeasibleError as exc:
        if await _cancel_if_requested(session, job_id, session_id):
            return
        await fail_job(session, job_id, "infeasible", exc.message, exc.details)
        await record_session_event(session, session_id)
        return
    except SsaError as exc:
        if await _cancel_if_requested(session, job_id, session_id):
            return
        await fail_job(session, job_id, exc.code, exc.message, exc.details)
        await record_session_event(session, session_id)
        return
    except Exception as exc:
        if await _cancel_if_requested(session, job_id, session_id):
            return
        # 不把异常文本回显给调用方，避免泄露 DSN、路径等内部细节；traceback 仅入日志。
        logger.exception("orchestration job failed job_id=%s error_type=%s", job_id, type(exc).__name__)
        await fail_job(session, job_id, "internal_error", "编排执行异常", {"type": type(exc).__name__})
        await record_session_event(session, session_id)
        return

    if await _cancel_if_requested(session, job_id, session_id):
        return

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


async def worker_loop(deps: Deps, poll_interval: float = IDLE_POLL_INTERVAL_S) -> None:
    while True:
        processed = False
        try:
            async for session in get_session():
                ids = await pending_job_ids(session, JOB_KIND, limit=1)
                if ids:
                    await run_orchestration_job(session, ids[0], deps)
                    processed = True
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("orchestration worker poll failed")
        if not processed:
            await asyncio.sleep(poll_interval)
