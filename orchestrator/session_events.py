"""会话进度事件的写入与读取。

SSE 以前每 0.5s 轮询会话/任务快照，两次轮询之间完成的状态变化会被合并丢失。
这里把每次变化按自增 id 落一行，流式接口按 id 顺序回放，并支持 ``Last-Event-ID`` 续传。
"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from common.jobs import get_job
from common.models import ScheduleSession, SessionEvent


async def record_session_event(session: AsyncSession, session_id: str) -> None:
    """记录当前会话阶段与任务状态；任务状态保持不变时不写，避免无意义的重复行。"""
    record = await session.get(ScheduleSession, session_id, populate_existing=True)
    if record is None:
        return
    status: str | None = None
    progress = 0
    message: str | None = None
    if record.latest_job_id:
        job = await get_job(session, record.latest_job_id)
        status, progress, message = job.status, job.progress, job.message
    latest = await session.scalar(
        select(SessionEvent)
        .where(SessionEvent.session_id == session_id)
        .order_by(SessionEvent.id.desc())
        .limit(1)
    )
    if latest is not None and (
        latest.stage,
        latest.status,
        latest.progress,
        latest.message,
    ) == (record.stage, status, progress, message):
        return
    session.add(
        SessionEvent(
            session_id=session_id,
            stage=record.stage,
            status=status,
            progress=progress,
            message=message,
        )
    )
    await session.commit()


async def list_session_events(
    session: AsyncSession, session_id: str, after_id: int = 0, limit: int = 100
) -> list[dict]:
    """返回普通字典：调用方读完会立即归还连接，ORM 实例随后会被 rollback 过期。"""
    rows = await session.scalars(
        select(SessionEvent)
        .where(SessionEvent.session_id == session_id, SessionEvent.id > after_id)
        .order_by(SessionEvent.id)
        .limit(limit)
    )
    return [
        {
            "id": row.id,
            "stage": row.stage,
            "status": row.status,
            "progress": row.progress,
            "message": row.message,
        }
        for row in rows
    ]