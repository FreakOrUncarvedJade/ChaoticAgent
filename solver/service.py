import asyncio
from contextlib import asynccontextmanager, suppress
from typing import Annotated

from fastapi import Depends, FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from common.config import get_settings
from common.db import get_session
from common.errors import SsaError
from common.ids import idempotency_key as make_key
from common.jobs import cancel_requested, create_job, get_job, request_cancel
from common.logging import setup_logging
from common.trace import TraceMiddleware
from constraints.dsl.models import ScheduleProblem
from solver.model import Assignment
from solver.objective import ObjectiveWeights
from solver.solve import solve
from solver.worker import worker_loop

setup_logging()


class SolveRequest(BaseModel):
    problem: ScheduleProblem
    time_limit_s: float | None = Field(default=None, gt=0)
    locked: list[Assignment] = Field(default_factory=list)
    # 上一版/已发布排班：作为“尽量少改”的软目标参考表
    reference: list[Assignment] = Field(default_factory=list)
    weights: ObjectiveWeights | None = None
    # 员工同构时的字典序对称破除；默认关闭，见 solver/symmetry.py 的说明
    symmetry_breaking: bool = False


@asynccontextmanager
async def lifespan(_app: FastAPI):
    task = asyncio.create_task(worker_loop("solve"))
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


app = FastAPI(title="SSA Solver Service", version="0.1.0", lifespan=lifespan)
app.add_middleware(TraceMiddleware, service="solver")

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


def _job_view(job) -> dict:
    return {
        "job_id": job.id,
        "status": job.status,
        "progress": job.progress,
        "message": job.message,
        "result": job.result,
        "error": job.error,
    }


@app.get("/healthz")
async def healthz() -> dict:
    return {"status": "ok", "service": "solver"}


@app.post("/v1/solve-jobs", status_code=202)
async def submit(body: SolveRequest, session: SessionDep) -> dict:
    payload = body.model_dump(mode="json")
    job, _created = await create_job(
        session,
        kind="solve",
        payload=payload,
        idempotency_key=make_key("solve", payload),
    )
    return _job_view(job)


@app.get("/v1/solve-jobs/{job_id}")
async def job_status(job_id: str, session: SessionDep) -> dict:
    job = await get_job(session, job_id)
    return {**_job_view(job), "cancel_requested": await cancel_requested(session, job_id)}


@app.post("/v1/solve-jobs/{job_id}/cancel", status_code=202)
async def cancel(job_id: str, session: SessionDep) -> dict:
    job = await request_cancel(session, job_id)
    return {"job_id": job.id, "status": job.status}


@app.post("/v1/solve-now")
async def solve_now(body: SolveRequest) -> dict:
    # 内部同步接口：不可行也返回 200 + status="infeasible"，由调用方读取 status 区分终态。
    time_limit = min(body.time_limit_s or 10.0, get_settings().solver_max_time_s)
    result = await asyncio.to_thread(
        solve,
        body.problem,
        time_limit_s=time_limit,
        locked=body.locked,
        weights=body.weights,
        reference=body.reference,
        symmetry_breaking=body.symmetry_breaking,
    )
    return result.as_dict()
