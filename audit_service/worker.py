"""审计任务消费者：同一 Job 只处理一次，失败可重试。"""

import asyncio
import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from audit_service.pipeline import BudgetExceeded, run_audit
from common.audit_isolation import write_isolated
from common.audit_settings import get_baseline
from common.audit_status import IN_FLIGHT_STATUSES, progress_for
from common.db import get_session
from common.errors import SsaError
from common.jobs import claim_job, fail_job, finish_job, pending_job_ids, requeue_job, set_progress
from common.models import DocAudit, Job, utcnow

logger = logging.getLogger(__name__)

JOB_KIND = "doc_audit"
POLL_INTERVAL_S = 1.0
WORKER_STATE = {"alive": False}


async def _safe_rollback(session: AsyncSession) -> None:
    try:
        await session.rollback()
    except Exception:
        logger.exception("audit worker rollback failed")


async def _fail(session: AsyncSession, audit_id: str, job_id: str, exc: SsaError) -> None:
    """尽力把终态落库：任一步失败只记日志，不向调用方抛二次异常。"""
    await _safe_rollback(session)
    try:
        audit = await session.get(DocAudit, audit_id)
        if audit is not None:
            audit.status = "failed"
            audit.stage = "failed"
            audit.finished_at = utcnow()
            audit.report_json = {"error": exc.message}
            await session.commit()
    except Exception:
        logger.exception("mark audit %s failed error", audit_id)
        await _safe_rollback(session)
    try:
        await fail_job(session, job_id, exc.code, exc.message, exc.details)
    except Exception:
        logger.exception("mark job %s failed error", job_id)


async def _needs_review(
    session: AsyncSession, audit_id: str, job_id: str, message: str, *, budget_exceeded: bool
) -> None:
    await session.rollback()
    audit = await session.get(DocAudit, audit_id)
    if audit is None:
        await finish_job(session, job_id, {"skipped": True})
        return
    audit.status = "needs_review"
    audit.stage = "done"
    audit.budget_exceeded = budget_exceeded
    audit.finished_at = utcnow()
    report = audit.report_json or {}
    report["review_hint"] = message
    audit.report_json = report
    await session.commit()
    await finish_job(session, job_id, {"audit_id": audit.id, "status": audit.status})


async def _finalize(session: AsyncSession, audit: DocAudit, job_id: str, outcome, deps) -> None:
    if outcome.status == "allowed":
        audit.status = "ingesting"
        audit.stage = "ingesting"
        await session.commit()
        await set_progress(session, job_id, progress_for("ingesting"))
        try:
            await deps.kb.ingest(audit.name, audit.content, scope=audit.scope)
        except SsaError as exc:
            await _fail(session, audit.id, job_id, exc)
            return
        audit.status = "ingested"
    else:
        # 未通过审计的原文只写隔离副本，绝不进入知识库。
        try:
            audit.isolated_path = write_isolated(audit.id, audit.content, outcome.report)
        except OSError as exc:
            await _fail(
                session,
                audit.id,
                job_id,
                SsaError("隔离区写入失败", details={"cause": type(exc).__name__}),
            )
            return
        audit.status = outcome.status

    audit.stage = "done"
    audit.verdict = outcome.verdict
    audit.risk_score = outcome.risk_score
    audit.report_json = outcome.report
    audit.finished_at = utcnow()
    await session.commit()
    await finish_job(
        session,
        job_id,
        {
            "audit_id": audit.id,
            "status": audit.status,
            "verdict": outcome.verdict,
            "risk_score": outcome.risk_score,
        },
    )


async def run_job(session: AsyncSession, job_id: str, deps) -> None:
    job = await claim_job(session, job_id)
    if job is None:
        return
    audit_id = (job.payload or {}).get("audit_id")
    audit = await session.get(DocAudit, audit_id) if audit_id else None
    if audit is None or audit.status != "pending":
        await finish_job(session, job_id, {"skipped": True})
        return

    try:
        baseline = await get_baseline(session)
        outcome = await run_audit(session, audit, deps, job_id=job_id, baseline=baseline)
    except BudgetExceeded:
        await _needs_review(
            session, audit_id, job_id, "审计 token 超出预算，转人工复核", budget_exceeded=True
        )
        return
    except Exception:
        logger.exception("audit job %s crashed", job_id)
        await _fail(session, audit_id, job_id, SsaError("审计任务执行失败"))
        return

    # 收尾阶段同样兜底：意外异常不能让 Job 永久停在 running、audit 永久停在 ingesting。
    try:
        await _finalize(session, audit, job_id, outcome, deps)
    except Exception:
        logger.exception("audit job %s finalize crashed", job_id)
        await _fail(session, audit_id, job_id, SsaError("审计任务收尾失败"))


async def run_once(session: AsyncSession, deps) -> bool:
    ids = await pending_job_ids(session, JOB_KIND, limit=1)
    if not ids:
        return False
    await run_job(session, ids[0], deps)
    return True


async def reclaim_stale(session: AsyncSession) -> int:
    """启动时回收上次进程崩溃遗留的 running 任务。

    审计 Job 只由单个 worker 进程消费，进程退出后不会再有别的实例完成它；
    若不复位，审计会永久卡在 reading/analyzing 等中间态，Job 也永远停在 running。
    历史 token_usage 保留，避免回收后绕过单文档预算。
    """
    jobs = list(await session.scalars(select(Job).where(Job.kind == JOB_KIND, Job.status == "running")))
    for job in jobs:
        audit_id = (job.payload or {}).get("audit_id")
        audit = await session.get(DocAudit, audit_id) if audit_id else None
        if audit is not None and audit.status in IN_FLIGHT_STATUSES:
            audit.status = "pending"
            audit.stage = "pending"
            audit.verdict = None
            audit.risk_score = 0
            audit.budget_exceeded = False
            audit.report_json = None
            audit.isolated_path = None
            audit.finished_at = None
            await session.commit()
        await requeue_job(session, job.id)
        logger.warning("reclaimed stale audit job %s", job.id)
    return len(jobs)


async def worker_loop(deps, poll_interval: float = POLL_INTERVAL_S) -> None:
    WORKER_STATE["alive"] = True
    try:
        try:
            async for session in get_session():
                await reclaim_stale(session)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("audit worker stale reclaim failed")
        while True:
            try:
                async for session in get_session():
                    await run_once(session, deps)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("audit worker loop error")
            await asyncio.sleep(poll_interval)
    finally:
        WORKER_STATE["alive"] = False
