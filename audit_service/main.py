"""文档审计服务入口：8007，仅内网使用。"""

import asyncio
import hmac
from contextlib import asynccontextmanager, suppress
from typing import Annotated

from fastapi import Depends, FastAPI, Header, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from audit_service.deps import build_deps
from audit_service.worker import JOB_KIND, WORKER_STATE, worker_loop
from common.config import get_settings, validate_runtime_settings
from common.db import get_session
from common.errors import SsaError
from common.jobs import pending_job_ids
from common.logging import setup_logging
from common.trace import TraceMiddleware


class ServiceTokenNotConfigured(SsaError):
    code, http_status = "audit_not_configured", 503


class ServiceTokenInvalid(SsaError):
    code, http_status = "unauthorized", 401


setup_logging()


@asynccontextmanager
async def lifespan(app: FastAPI):
    validate_runtime_settings()
    deps = build_deps()
    app.state.deps = deps
    task = asyncio.create_task(worker_loop(deps))
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


app = FastAPI(title="SSA Audit Service", version="0.1.0", lifespan=lifespan)
app.add_middleware(TraceMiddleware, service="audit")


@app.exception_handler(SsaError)
async def _ssa_error_handler(_request: Request, exc: SsaError) -> JSONResponse:
    return JSONResponse(status_code=exc.http_status, content=jsonable_encoder(exc.to_payload()))


def _require_token(token: str) -> None:
    expected = get_settings().service_token
    if not expected:
        raise ServiceTokenNotConfigured("审计服务令牌未配置")
    if not hmac.compare_digest(token.encode("utf-8"), expected.encode("utf-8")):
        raise ServiceTokenInvalid("服务令牌无效")


@app.get("/healthz")
async def healthz(
    session: Annotated[AsyncSession, Depends(get_session)],
    token: Annotated[str, Header(alias="X-SSA-Service-Token")] = "",
) -> dict:
    _require_token(token)
    waiting = len(await pending_job_ids(session, JOB_KIND, limit=200))
    return {
        "status": "ok",
        "service": "audit",
        "pending": waiting,
        "worker": "running" if WORKER_STATE.get("alive", False) else "stopped",
    }