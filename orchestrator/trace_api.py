"""trace 查询接口：按 trace_id 看完整链路，按 session_id 看最近的调用链列表。"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from common.db import get_session
from common.errors import NotFoundError
from common.models import TraceSpan

router = APIRouter(tags=["trace"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]


def _span_payload(span: TraceSpan) -> dict[str, Any]:
    return {
        "id": span.id,
        "ts": span.ts,
        "trace_id": span.trace_id,
        "span_id": span.span_id,
        "parent_span_id": span.parent_span_id,
        "service": span.service,
        "node": span.node,
        "kind": span.kind,
        "status": span.status,
        "error_code": span.error_code,
        "model": span.model,
        "prompt_tokens": span.prompt_tokens,
        "completion_tokens": span.completion_tokens,
        "duration_ms": span.duration_ms,
        "attrs": span.attrs or {},
    }


@router.get("/v1/traces/{trace_id}")
async def get_trace(trace_id: str, session: SessionDep) -> dict[str, Any]:
    rows = (
        await session.scalars(select(TraceSpan).where(TraceSpan.trace_id == trace_id).order_by(TraceSpan.id))
    ).all()
    if not rows:
        raise NotFoundError("trace 不存在", details={"trace_id": trace_id})
    return {
        "trace_id": trace_id,
        "session_id": rows[0].session_id,
        "spans": [_span_payload(span) for span in rows],
    }


@router.get("/v1/sessions/{session_id}/traces")
async def list_session_traces(
    session_id: str,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> list[dict[str, Any]]:
    error_count = func.sum(case((TraceSpan.status == "error", 1), else_=0))
    stmt = (
        select(
            TraceSpan.trace_id,
            func.min(TraceSpan.ts).label("started_at"),
            func.max(TraceSpan.ts).label("finished_at"),
            func.count(TraceSpan.id).label("span_count"),
            error_count.label("error_count"),
        )
        .where(TraceSpan.session_id == session_id)
        .group_by(TraceSpan.trace_id)
        .order_by(func.max(TraceSpan.ts).desc())
        .limit(limit)
    )
    rows = (await session.execute(stmt)).all()
    return [
        {
            "trace_id": row.trace_id,
            "started_at": row.started_at,
            "finished_at": row.finished_at,
            "span_count": int(row.span_count),
            "error_count": int(row.error_count or 0),
        }
        for row in rows
    ]