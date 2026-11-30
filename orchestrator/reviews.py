from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from common.errors import ConflictError
from common.ids import idempotency_key
from common.jobs import create_job
from common.models import Job


async def submit_review(
    session: AsyncSession,
    *,
    session_id: str,
    review_id: str,
    gate: str,
    decision: str,
    comment: str | None = None,
    edited_problem: dict | None = None,
    edited_solution: dict | None = None,
    locks: list[dict] | None = None,
    actor: str = "admin",
) -> tuple[str, bool]:
    if decision not in {"approve", "reject"}:
        raise ConflictError("审核决定只能是 approve 或 reject", details={"decision": decision})
    key = idempotency_key("review", {"session_id": session_id, "review_id": review_id})
    # 预查命中直接返回，避免重复创建；create_job 的唯一键作为并发兜底。
    existing = await session.scalar(select(Job).where(Job.idempotency_key == key))
    if existing is not None:
        return existing.id, False
    resume = {
        "decision": decision,
        "comment": comment or "",
        "review_id": review_id,
        "actor": actor,
    }
    if edited_problem is not None:
        resume["edited_problem"] = edited_problem
    if gate == "result" and decision == "approve" and edited_solution is not None:
        # 只在结果 gate 通过时携带人工改班结果；驳回或约束 gate 不消费它。
        resume["edited_solution"] = edited_solution
    if gate == "result" and decision == "reject" and not locks:
        resume["locks"] = []
    if locks is not None:
        resume["locks"] = locks
    job, created = await create_job(
        session,
        kind="orchestrate",
        payload={"session_id": session_id, "resume": resume, "gate": gate},
        session_id=session_id,
        idempotency_key=key,
    )
    return job.id, created
