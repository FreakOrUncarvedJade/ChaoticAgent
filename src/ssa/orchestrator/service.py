import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Annotated

import httpx
from fastapi import Depends, FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from ssa.common.config import get_settings
from ssa.common.db import get_session
from ssa.common.errors import ConflictError, NotFoundError, SsaError, UpstreamError
from ssa.common.ids import new_id
from ssa.common.jobs import TERMINAL, create_job, get_job, request_cancel
from ssa.common.llm import build_llm
from ssa.common.logging import setup_logging
from ssa.common.models import ScheduleSession
from ssa.constraints.dsl.models import ScheduleProblem
from ssa.constraints.dsl.templates import load_template
from ssa.orchestrator import reviews
from ssa.orchestrator.audit import AuditAdapter, AuditRepo
from ssa.orchestrator.clients import HttpConstraintClient, HttpSolverClient
from ssa.orchestrator.pipeline import Deps
from ssa.orchestrator.state import initial_state
from ssa.orchestrator.worker import worker_loop

setup_logging()

JOB_KIND = "orchestrate"
SSE_POLL_INTERVAL_S = 0.5
SSE_KEEPALIVE_S = 20.0
FINAL_STATUSES = {status.value for status in TERMINAL}


class StartIn(BaseModel):
    requirement_text: str = Field(min_length=1, max_length=4000)
    scenario_id: str | None = None
    template: str = "call_center"
    time_limit_s: float | None = Field(default=None, gt=0)


class ReviewIn(BaseModel):
    review_id: str
    gate: str
    decision: str
    comment: str | None = None
    edited_problem: dict | None = None
    locks: list[dict] | None = None


def build_deps() -> Deps:
    settings = get_settings()
    return Deps(
        llm=build_llm(settings),
        constraints=HttpConstraintClient(settings.constraint_url),
        solver=HttpSolverClient(settings.solver_url),
        audit=AuditAdapter(),
        settings=settings,
    )


@asynccontextmanager
async def lifespan(_app: FastAPI):
    deps = build_deps()
    _app.state.deps = deps
    task = asyncio.create_task(worker_loop(deps))
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


app = FastAPI(title="SSA Orchestrator", version="0.1.0", lifespan=lifespan)

SessionDep = Annotated[AsyncSession, Depends(get_session)]


@app.exception_handler(SsaError)
async def _ssa_error_handler(_request: Request, exc: SsaError) -> JSONResponse:
    return JSONResponse(status_code=exc.http_status, content=jsonable_encoder(exc.to_payload()))


@app.exception_handler(RequestValidationError)
async def _request_validation_handler(_request: Request, exc: RequestValidationError) -> JSONResponse:
    return JSONResponse(
        status_code=422,
        content=jsonable_encoder(
            {
                "code": "validation_error",
                "message": "请求参数校验失败",
                "details": {"errors": exc.errors()},
            }
        ),
    )


@app.get("/healthz")
async def healthz() -> dict:
    return {"status": "ok", "service": "orchestrator"}


async def _load_problem(scenario_id: str | None, template: str) -> ScheduleProblem:
    """指定 scenario_id 时从 data 服务取场景 DSL；否则用内置模板。"""
    if not scenario_id:
        return load_template(template)
    settings = get_settings()
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.get(f"{settings.data_url}/v1/scenarios/{scenario_id}")
    if resp.status_code == 404:
        raise NotFoundError("场景不存在", details={"scenario_id": scenario_id})
    if resp.status_code >= 400:
        raise UpstreamError(
            "数据服务返回异常",
            details={"scenario_id": scenario_id, "status": resp.status_code},
        )
    return ScheduleProblem.model_validate(resp.json()["payload"])


@app.post("/v1/sessions", status_code=202)
async def start_session(body: StartIn, session: SessionDep) -> dict:
    base = await _load_problem(body.scenario_id, body.template)
    session_id = new_id("ses")
    record = ScheduleSession(
        id=session_id,
        requirement_text=body.requirement_text,
        scenario_id=body.scenario_id,
        base_problem=base.model_dump(mode="json"),
        stage="created",
    )
    session.add(record)
    await session.commit()
    job, _created = await create_job(
        session,
        kind=JOB_KIND,
        payload={
            "session_id": session_id,
            "state": initial_state(
                session_id=session_id,
                requirement_text=body.requirement_text,
                base_problem=base,
                time_limit_s=body.time_limit_s,
            ),
        },
        session_id=session_id,
    )
    record.latest_job_id = job.id
    await session.commit()
    return {"session_id": session_id, "job_id": job.id, "status": job.status}


@app.get("/v1/sessions/{session_id}")
async def session_detail(session_id: str, session: SessionDep) -> dict:
    record = await session.get(ScheduleSession, session_id)
    if record is None:
        raise NotFoundError("会话不存在", details={"session_id": session_id})
    job = await get_job(session, record.latest_job_id) if record.latest_job_id else None
    # 等待审核的 gate 由 worker 写入会话列；job.result 此时为空，不能从 result 取。
    gate = record.pending_gate
    result_gate = bool(gate) and gate.get("gate") == "result"
    solution = gate.get("solution") if result_gate else None
    explanation = gate.get("explanation") if result_gate else None
    if gate is None and job is not None:
        # 发布完成后 gate 已清空，排班与解释从审计版本回填，供前端直接展示。
        version = (job.result or {}).get("version")
        if isinstance(version, int):
            try:
                payload = await AuditRepo(session).get_version(session_id, version)
            except NotFoundError:
                payload = None
            if payload:
                solution = payload.get("solution")
                explanation = payload.get("explanation")
    return {
        "session_id": session_id,
        "stage": record.stage,
        "status": job.status if job else None,
        "pending_gate": gate,
        "solution": solution,
        "explanation": explanation,
        "error": job.error if job else None,
        "audit_versions": await AuditRepo(session).list_versions(session_id),
    }


@app.post("/v1/sessions/{session_id}/reviews", status_code=202)
async def submit_session_review(session_id: str, body: ReviewIn, session: SessionDep) -> dict:
    if body.decision not in {"approve", "reject"}:
        raise ConflictError("审核决定只能是 approve 或 reject", details={"decision": body.decision})
    record = await session.get(ScheduleSession, session_id)
    if record is None:
        raise NotFoundError("会话不存在", details={"session_id": session_id})
    job_id, created = await reviews.submit_review(
        session,
        session_id=session_id,
        review_id=body.review_id,
        gate=body.gate,
        decision=body.decision,
        comment=body.comment,
        edited_problem=body.edited_problem,
        locks=body.locks,
    )
    if not created:
        # 幂等命中：不写库，保持 latest_job_id 指向原始任务，避免同一审核重复推进指针。
        return {"job_id": job_id, "duplicate": True}
    record.latest_job_id = job_id
    # gate 已被受理，清空等待态，避免详情继续回放旧审核内容。
    record.pending_gate = None
    await session.commit()
    return {"job_id": job_id, "duplicate": False}


@app.post("/v1/sessions/{session_id}/cancel", status_code=202)
async def cancel_session(session_id: str, session: SessionDep) -> dict:
    record = await session.get(ScheduleSession, session_id)
    if record is None:
        raise NotFoundError("会话不存在", details={"session_id": session_id})
    if record.latest_job_id is None:
        return {"cancelled": False}
    # 终态任务由 request_cancel 抛 409，保留该语义给调用方区分。
    await request_cancel(session, record.latest_job_id)
    return {"cancelled": True}


async def _event_stream(session_id: str, request: Request) -> AsyncIterator[str]:
    last_payload: str | None = None
    idle_s = 0.0
    while True:
        if await request.is_disconnected():
            return
        found = False
        stage = ""
        status: str | None = None
        progress = 0
        message: str | None = None
        # SSE 可能长时间存活：每轮新开 session，读完立即归还连接，不复用请求级 session。
        async for poll_session in get_session():
            record = await poll_session.get(ScheduleSession, session_id, populate_existing=True)
            if record is not None:
                found = True
                stage = record.stage
                if record.latest_job_id:
                    job = await get_job(poll_session, record.latest_job_id)
                    status, progress, message = job.status, job.progress, job.message
            await poll_session.rollback()
        if not found:
            yield 'event: error\ndata: {"code": "not_found"}\n\n'
            return
        payload = json.dumps(
            {"stage": stage, "status": status, "progress": progress, "message": message},
            ensure_ascii=False,
        )
        if payload != last_payload:
            last_payload = payload
            idle_s = 0.0
            yield f"data: {payload}\n\n"
        else:
            idle_s += SSE_POLL_INTERVAL_S
            if idle_s >= SSE_KEEPALIVE_S:
                idle_s = 0.0
                yield ": keep-alive\n\n"
        # waiting_human 不是终态：保持连接等待人工审核结果。
        if status in FINAL_STATUSES:
            return
        await asyncio.sleep(SSE_POLL_INTERVAL_S)


@app.get("/v1/sessions/{session_id}/events")
async def session_events(session_id: str, request: Request, session: SessionDep) -> StreamingResponse:
    record = await session.get(ScheduleSession, session_id)
    if record is None:
        raise NotFoundError("会话不存在", details={"session_id": session_id})
    return StreamingResponse(
        _event_stream(session_id, request),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/v1/sessions/{session_id}/audit")
async def session_audit(session_id: str, session: SessionDep) -> list[dict]:
    return await AuditRepo(session).list_versions(session_id)


@app.get("/v1/sessions/{session_id}/audit/{a}/diff/{b}")
async def audit_diff(session_id: str, a: int, b: int, session: SessionDep) -> dict:
    return await AuditRepo(session).diff_versions(session_id, a, b)
