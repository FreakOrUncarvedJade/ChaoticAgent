import asyncio
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from common.db import get_session
from common.errors import NotFoundError, SsaError
from common.jobs import create_job, get_job
from common.logging import setup_logging
from common.trace import TraceMiddleware
from evalsvc.worker import EvalRequest, worker_loop

setup_logging()

REPORT_FORMAT = Literal["json", "csv", "md"]
EVAL_DEADLINE_MINUTES = 20


@asynccontextmanager
async def lifespan(_app: FastAPI):
    task = asyncio.create_task(worker_loop())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


app = FastAPI(title="SSA Eval", version="0.1.0", lifespan=lifespan)
app.add_middleware(TraceMiddleware, service="eval")


@app.exception_handler(SsaError)
async def _ssa_error_handler(_request, exc: SsaError):
    return JSONResponse(status_code=exc.http_status, content=exc.to_payload())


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
    return {"status": "ok", "service": "eval"}


@app.post("/v1/eval-jobs", status_code=202)
async def create_eval_job(body: EvalRequest, session: Annotated[AsyncSession, Depends(get_session)]) -> dict:
    job, _ = await create_job(
        session,
        kind="eval",
        payload={"request": body.model_dump()},
        deadline_at=datetime.now(UTC) + timedelta(minutes=EVAL_DEADLINE_MINUTES),
    )
    return {"job_id": job.id}


@app.get("/v1/eval-jobs/{job_id}")
async def get_eval_job(job_id: str, session: Annotated[AsyncSession, Depends(get_session)]) -> dict:
    job = await get_job(session, job_id)
    return {
        "job_id": job.id,
        "status": job.status,
        "progress": job.progress,
        "message": job.message,
        "result": job.result,
        "error": job.error,
    }


@app.get("/v1/eval-jobs/{job_id}/report")
async def download_report(
    job_id: str,
    session: Annotated[AsyncSession, Depends(get_session)],
    format: REPORT_FORMAT = "json",
):
    job = await get_job(session, job_id)
    artifacts = (job.result or {}).get("artifacts", {})
    path = artifacts.get(format)
    if not path or not Path(path).exists():
        raise NotFoundError("报告不存在", details={"job_id": job_id, "format": format})
    return FileResponse(path)
