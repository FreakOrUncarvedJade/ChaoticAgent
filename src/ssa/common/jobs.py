from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ssa.common.errors import ConflictError, NotFoundError
from ssa.common.ids import new_id
from ssa.common.models import Job


def utcnow() -> datetime:
    return datetime.now(UTC)


class JobStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    WAITING_HUMAN = "waiting_human"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMEOUT = "timeout"


TERMINAL = {JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED, JobStatus.TIMEOUT}

# 这些终态没有可复用的产物，允许同一幂等键重试；成功态必须继续复用原任务。
RETRYABLE_FAILURES = [JobStatus.FAILED.value, JobStatus.CANCELLED.value, JobStatus.TIMEOUT.value]


async def get_job(session: AsyncSession, job_id: str) -> Job:
    # State writers use Core UPDATE, which bypasses the ORM identity map, so a job
    # object loaded earlier in the same session must be refreshed from the database.
    job = await session.get(Job, job_id, populate_existing=True)
    if job is None:
        raise NotFoundError("任务不存在", details={"job_id": job_id})
    return job


async def create_job(
    session: AsyncSession,
    *,
    kind: str,
    payload: dict,
    session_id: str | None = None,
    idempotency_key: str | None = None,
    deadline_at: datetime | None = None,
) -> tuple[Job, bool]:
    if idempotency_key:
        existing = await session.scalar(select(Job).where(Job.idempotency_key == idempotency_key))
        if existing is not None and existing.status in RETRYABLE_FAILURES:
            # 失败/取消/超时的任务先释放幂等键再新建，旧任务行原样保留作为历史；
            # 条件 UPDATE 保证并发重试时只有一个请求能拿到释放权。
            await session.execute(
                update(Job)
                .where(Job.idempotency_key == idempotency_key, Job.status.in_(RETRYABLE_FAILURES))
                .values(idempotency_key=None, updated_at=utcnow())
            )
            await session.commit()
            existing = await session.scalar(select(Job).where(Job.idempotency_key == idempotency_key))
        if existing is not None:
            return existing, False
    job = Job(
        id=new_id("job"),
        kind=kind,
        status=JobStatus.PENDING.value,
        payload=payload,
        session_id=session_id,
        idempotency_key=idempotency_key,
        deadline_at=deadline_at,
    )
    session.add(job)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        existing = await session.scalar(select(Job).where(Job.idempotency_key == idempotency_key))
        if existing is None:
            raise
        return existing, False
    return job, True


async def claim_job(session: AsyncSession, job_id: str) -> Job | None:
    result = await session.execute(
        update(Job)
        .where(Job.id == job_id, Job.status == JobStatus.PENDING.value)
        .values(
            status=JobStatus.RUNNING.value,
            started_at=utcnow(),
            updated_at=utcnow(),
            attempts=Job.attempts + 1,
        )
    )
    matched = result.rowcount or 0
    await session.commit()
    if matched == 0:
        return None
    job = await get_job(session, job_id)
    deadline = job.deadline_at
    if deadline is not None and deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=UTC)
    if deadline is not None and deadline < utcnow():
        await mark_timeout(session, job_id)
        return None
    return job


async def pending_job_ids(session: AsyncSession, kind: str, limit: int = 1) -> list[str]:
    rows = await session.scalars(
        select(Job.id)
        .where(Job.kind == kind, Job.status == JobStatus.PENDING.value)
        .order_by(Job.created_at)
        .limit(limit)
    )
    return list(rows)


async def set_progress(session: AsyncSession, job_id: str, percent: int, message: str | None = None) -> None:
    await session.execute(
        update(Job)
        .where(Job.id == job_id)
        .values(progress=max(0, min(100, percent)), message=message, updated_at=utcnow())
    )
    await session.commit()


async def finish_job(session: AsyncSession, job_id: str, result: dict) -> None:
    await session.execute(
        update(Job)
        .where(Job.id == job_id)
        .values(
            status=JobStatus.SUCCEEDED.value,
            result=result,
            progress=100,
            finished_at=utcnow(),
            updated_at=utcnow(),
        )
    )
    await session.commit()


async def fail_job(
    session: AsyncSession, job_id: str, code: str, message: str, details: dict | None = None
) -> None:
    await session.execute(
        update(Job)
        .where(Job.id == job_id)
        .values(
            status=JobStatus.FAILED.value,
            error={"code": code, "message": message, "details": details or {}},
            finished_at=utcnow(),
            updated_at=utcnow(),
        )
    )
    await session.commit()


async def _close(session: AsyncSession, job_id: str, status: JobStatus) -> None:
    await session.execute(
        update(Job)
        .where(Job.id == job_id)
        .values(status=status.value, finished_at=utcnow(), updated_at=utcnow())
    )
    await session.commit()


async def mark_cancelled(session: AsyncSession, job_id: str) -> None:
    await _close(session, job_id, JobStatus.CANCELLED)


async def mark_timeout(session: AsyncSession, job_id: str) -> None:
    await _close(session, job_id, JobStatus.TIMEOUT)


async def mark_waiting_human(session: AsyncSession, job_id: str, message: str) -> None:
    await session.execute(
        update(Job)
        .where(Job.id == job_id)
        .values(status=JobStatus.WAITING_HUMAN.value, message=message, updated_at=utcnow())
    )
    await session.commit()


async def request_cancel(session: AsyncSession, job_id: str) -> Job:
    job = await get_job(session, job_id)
    if job.status in {s.value for s in TERMINAL}:
        raise ConflictError("任务已结束，无法取消", details={"status": job.status})
    await session.execute(
        update(Job)
        .where(Job.id == job_id)
        .values(
            cancel_requested=True, status=JobStatus.CANCELLED.value, updated_at=utcnow(), finished_at=utcnow()
        )
    )
    await session.commit()
    return await get_job(session, job_id)


async def cancel_requested(session: AsyncSession, job_id: str) -> bool:
    return bool(await session.scalar(select(Job.cancel_requested).where(Job.id == job_id)))


async def requeue_job(session: AsyncSession, job_id: str) -> None:
    await session.execute(
        update(Job)
        .where(Job.id == job_id)
        .values(status=JobStatus.PENDING.value, progress=0, cancel_requested=False, updated_at=utcnow())
    )
    await session.commit()
