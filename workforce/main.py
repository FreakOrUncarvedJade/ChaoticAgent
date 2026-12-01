from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from common.errors import SsaError
from common.trace import TraceMiddleware
from workforce import (
    availability_api,
    calendar_api,
    employees_api,
    gaps_api,
    internal_api,
    leave_api,
    me_api,
    notifications_api,
    operations_api,
    publications_api,
    swap_api,
    teams_api,
)
from workforce.assistant import api as assistant_api
from workforce.assistant import notes
from workforce.config import get_workforce_settings
from workforce.db import init_db, make_engine


@asynccontextmanager
async def lifespan(_app: FastAPI):
    if not get_workforce_settings().orchestrator_url:
        raise RuntimeError("SSA_ORCHESTRATOR_URL is required to start workforce")
    engine = make_engine()
    await init_db(engine)
    yield
    await engine.dispose()


app = FastAPI(title="SSA Workforce", version="0.1.0", lifespan=lifespan)
app.add_middleware(TraceMiddleware, service="workforce")
app.include_router(teams_api.router)
app.include_router(employees_api.router)
app.include_router(availability_api.router)
app.include_router(internal_api.router)
app.include_router(publications_api.router)
app.include_router(me_api.router)
app.include_router(notifications_api.router)
app.include_router(operations_api.router)
app.include_router(calendar_api.router)
app.include_router(leave_api.router)
app.include_router(swap_api.router)
app.include_router(gaps_api.router)
app.include_router(notes.router)
app.include_router(assistant_api.router)


@app.exception_handler(SsaError)
async def _ssa_error_handler(_request: Request, exc: SsaError) -> JSONResponse:
    return JSONResponse(status_code=exc.http_status, content=jsonable_encoder(exc.to_payload()))


@app.get("/healthz")
async def healthz() -> dict:
    return {"status": "ok", "service": "workforce"}
