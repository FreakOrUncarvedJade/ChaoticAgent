import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Annotated

from fastapi import Depends, FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ssa.common.config import Settings, get_settings
from ssa.common.db import get_session
from ssa.common.errors import ConflictError, NotFoundError, SsaError, ValidationError
from ssa.common.ids import new_id
from ssa.common.jobs import TERMINAL, create_job, get_job, request_cancel
from ssa.common.llm import build_llm
from ssa.common.logging import setup_logging
from ssa.common.models import ScheduleSession
from ssa.constraints.dsl.models import ScheduleProblem
from ssa.data.repository import get_scenario
from ssa.orchestrator import reviews
from ssa.orchestrator.clients import FakeConstraintClient, FakeSolverClient
from ssa.orchestrator.pipeline import Deps
from ssa.orchestrator.state import initial_state
from ssa.orchestrator.worker import worker_loop

setup_logging()

JOB_KIND = "orchestrate"
REVIEW_FIELDS = ("review_id", "gate", "decision")
SSE_POLL_INTERVAL_S = 0.4
SSE_MAX_DURATION_S = 120.0
FINAL_STATUSES = {status.value for status in TERMINAL} | {"waiting_human"}

_settings: Settings | None = None
_deps: Deps | None = None


def _get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = get_settings()
    return _settings


def _get_deps() -> Deps:
    global _deps
    if _deps is None:
        settings = _get_settings()
        _deps = Deps(
            llm=build_llm(settings),
            constraints=FakeConstraintClient(),
            solver=FakeSolverClient(),
            audit=None,
            settings=settings,
        )
    return _deps


class SessionIn(BaseModel):
    requirement_text: str = Field(min_length=1, max_length=4000)
    scenario_id: str | None = None
    base_problem: ScheduleProblem | None = None


def _job_view(job) -> dict:
    return {
        "job_id": job.id,
        "status": job.status,
        "progress": job.progress,
        "message": job.message,
        "result": job.result,
        "error": job.error,
    }


def _event_frame(record: ScheduleSession, job) -> dict:
    if job is None:
        view = {"job_id": None, "status": "pending", "progress": 0, "message": None, "result": None, "error": None}
    else:
        view = _job_view(job)
    return {"session_id": record.id, "stage": record.stage, "pending_gate": record.pending_gate, **view}


class OrchestratorService:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        deps: Deps,
        settings: Settings,
    ) -> None:
        self.session_factory = session_factory
        self.deps = deps
        self.settings = settings

    async def _resolve_problem(
        self,
        session: AsyncSession,
        scenario_id: str | None,
        base_problem: ScheduleProblem | None,
    ) -> ScheduleProblem:
        if scenario_id is not None:
            scenario = await get_scenario(session, scenario_id)
            return ScheduleProblem.model_validate(scenario.payload)
        if base_problem is None:
            raise ValidationError("必须提供 scenario_id 或 base_problem")
        return base_problem

    async def start_session(
        self,
        requirement_text: str,
        *,
        scenario_id: str | None = None,
        base_problem: ScheduleProblem | None = None,
    ) -> tuple[str, str]:
        async with self.session_factory() as session:
            problem = await self._resolve_problem(session, scenario_id, base_problem)
            session_id = new_id("ses")
            record = ScheduleSession(
                id=session_id,
                requirement_text=requirement_text,
                scenario_id=scenario_id,
                base_problem=problem.model_dump(mode="json"),
                stage="created",
            )
            session.add(record)
            job, _created = await create_job(
                session,
                kind=JOB_KIND,
                payload={
                    "session_id": session_id,
                    "state": initial_state(
                        session_id=session_id,
                        requirement_text=requirement_text,
                        base_problem=problem,
                    ),
                },
                session_id=session_id,
            )
            record.latest_job_id = job.id
            await session.commit()
            return session_id, job.id

    async def submit_review(self, session_id: str, body: dict) -> dict:
        if not isinstance(body, dict):
            raise ValidationError("审核请求体必须是对象")
        missing = [field for field in REVIEW_FIELDS if not body.get(field)]
        if missing:
            raise ValidationError("审核请求缺少必填字段", details={"missing": missing})
        decision = body["decision"]
        if decision not in {"approve", "reject"}:
            raise ConflictError("审核决定只能是 approve 或 reject", details={"decision": decision})
        async with self.session_factory() as session:
            record = await session.get(ScheduleSession, session_id)
            if record is None:
                raise NotFoundError("会话不存在", details={"session_id": session_id})
            job_id, created = await reviews.submit_review(
                session,
                session_id=session_id,
                review_id=body["review_id"],
                gate=body["gate"],
                decision=decision,
                comment=body.get("comment"),
                edited_problem=body.get("edited_problem"),
                locks=body.get("locks"),
            )
            if not created:
                return {"job_id": job_id, "duplicate": True}
            record.latest_job_id = job_id
            await session.commit()
            return {"job_id": job_id, "duplicate": False}

    async def get_session_detail(self, session_id: str) -> dict:
        async with self.session_factory() as session:
            record = await session.get(ScheduleSession, session_id)
            if record is None:
                raise NotFoundError("会话不存在", details={"session_id": session_id})
            job = await get_job(session, record.latest_job_id) if record.latest_job_id else None
            return {
                "session_id": record.id,
                "requirement_text": record.requirement_text,
                "scenario_id": record.scenario_id,
                "base_problem": record.base_problem,
                "stage": record.stage,
                "pending_gate": record.pending_gate,
                "latest_job_id": record.latest_job_id,
                "created_at": record.created_at,
                "job": _job_view(job) if job is not None else None,
            }


@asynccontextmanager
async def lifespan(_app: FastAPI):
    task = asyncio.create_task(worker_loop(_get_deps()))
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


app = FastAPI(title="SSA Orchestrator Service", version="0.1.0", lifespan=lifespan)

SessionDep = Annotated[AsyncSession, Depends(get_session)]


def get_orchestrator_service(session: SessionDep) -> OrchestratorService:
    maker = async_sessionmaker(session.bind, expire_on_commit=False)
    return OrchestratorService(maker, _get_deps(), _get_settings())


ServiceDep = Annotated[OrchestratorService, Depends(get_orchestrator_service)]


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


@app.post("/v1/sessions", status_code=202)
async def create_session(body: SessionIn, service: ServiceDep) -> dict:
    session_id, job_id = await service.start_session(
        body.requirement_text,
        scenario_id=body.scenario_id,
        base_problem=body.base_problem,
    )
    return {"session_id": session_id, "job_id": job_id}


@app.get("/v1/sessions/{session_id}")
async def session_detail(session_id: str, service: ServiceDep) -> dict:
    return await service.get_session_detail(session_id)


@app.post("/v1/sessions/{session_id}/reviews", status_code=202)
async def session_review(session_id: str, body: dict, service: ServiceDep) -> dict:
    return await service.submit_review(session_id, body)


@app.post("/v1/sessions/{session_id}/cancel", status_code=202)
async def cancel_session(session_id: str, session: SessionDep) -> dict:
    record = await session.get(ScheduleSession, session_id)
    if record is None:
        raise NotFoundError("会话不存在", details={"session_id": session_id})
    if record.latest_job_id is None:
        raise NotFoundError("会话没有可取消的任务", details={"session_id": session_id})
    job = await request_cancel(session, record.latest_job_id)
    return {"job_id": job.id, "status": job.status}


async def _event_stream(service: OrchestratorService, session_id: str, request: Request) -> AsyncIterator[str]:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + SSE_MAX_DURATION_S
    while True:
        if await request.is_disconnected():
            return
        async with service.session_factory() as session:
            record = await session.get(ScheduleSession, session_id)
            if record is None:
                yield 'data: {"error": "session_not_found"}\n\n'
                return
            job = await get_job(session, record.latest_job_id) if record.latest_job_id else None
            frame = _event_frame(record, job)
        yield f"data: {json.dumps(frame, ensure_ascii=False, default=str)}\n\n"
        if frame["status"] in FINAL_STATUSES:
            return
        if loop.time() >= deadline:
            return
        await asyncio.sleep(SSE_POLL_INTERVAL_S)


@app.get("/v1/sessions/{session_id}/events")
async def session_events(session_id: str, request: Request, service: ServiceDep) -> StreamingResponse:
    await service.get_session_detail(session_id)
    return StreamingResponse(
        _event_stream(service, session_id, request),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
