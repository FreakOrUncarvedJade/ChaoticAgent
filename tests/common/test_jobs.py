from datetime import UTC, datetime, timedelta

import pytest

from ssa.common.errors import ConflictError, NotFoundError
from ssa.common.jobs import (
    JobStatus,
    cancel_requested,
    claim_job,
    create_job,
    finish_job,
    get_job,
    mark_cancelled,
    request_cancel,
    set_progress,
)


async def test_create_job_is_idempotent(session):
    a, created_a = await create_job(session, kind="solve", payload={"x": 1}, idempotency_key="k1")
    b, created_b = await create_job(session, kind="solve", payload={"x": 1}, idempotency_key="k1")
    assert created_a is True and created_b is False
    assert a.id == b.id
    assert a.status == JobStatus.PENDING.value


async def test_claim_is_exclusive(session):
    job, _ = await create_job(session, kind="solve", payload={})
    first = await claim_job(session, job.id)
    second = await claim_job(session, job.id)
    assert first is not None and first.attempts == 1
    assert second is None


async def test_progress_and_finish(session):
    job, _ = await create_job(session, kind="solve", payload={})
    await claim_job(session, job.id)
    await set_progress(session, job.id, 40, "建模")
    mid = await get_job(session, job.id)
    assert mid.progress == 40
    assert mid.message == "建模"
    await finish_job(session, job.id, {"objective": 12.5})
    got = await get_job(session, job.id)
    assert got.progress == 100
    assert got.status == JobStatus.SUCCEEDED.value
    assert got.result == {"objective": 12.5}
    assert got.finished_at is not None


async def test_cancel_marks_request_only_for_active_jobs(session):
    job, _ = await create_job(session, kind="solve", payload={})
    await request_cancel(session, job.id)
    assert await cancel_requested(session, job.id) is True
    await mark_cancelled(session, job.id)
    got = await get_job(session, job.id)
    assert got.status == JobStatus.CANCELLED.value


async def test_cancel_finished_job_raises_conflict(session):
    job, _ = await create_job(session, kind="solve", payload={})
    await claim_job(session, job.id)
    await finish_job(session, job.id, {})
    with pytest.raises(ConflictError):
        await request_cancel(session, job.id)


async def test_missing_job_raises_not_found(session):
    with pytest.raises(NotFoundError):
        await get_job(session, "job_0000000000000000")


async def test_expired_deadline_marks_timeout_on_claim(session):
    past = datetime.now(UTC) - timedelta(seconds=1)
    job, _ = await create_job(session, kind="solve", payload={}, deadline_at=past)
    claimed = await claim_job(session, job.id)
    assert claimed is None
    assert (await get_job(session, job.id)).status == JobStatus.TIMEOUT.value
