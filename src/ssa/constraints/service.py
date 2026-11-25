import asyncio

import httpx
from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from ssa.common.config import get_settings
from ssa.common.errors import JobTimeoutError, NotFoundError, SsaError
from ssa.common.logging import setup_logging
from ssa.constraints.conflict import localize
from ssa.constraints.dsl.models import ScheduleProblem
from ssa.constraints.dsl.templates import TEMPLATE_NAMES, load_template
from ssa.constraints.validators.semantics import validate_problem

setup_logging()
app = FastAPI(title="SSA Constraint Service", version="0.1.0")


class ProblemIn(BaseModel):
    problem: ScheduleProblem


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
    return {"status": "ok", "service": "constraints"}


@app.get("/v1/templates")
async def templates() -> dict:
    return {"templates": list(TEMPLATE_NAMES)}


@app.get("/v1/templates/{name}")
async def template_detail(name: str) -> dict:
    try:
        return load_template(name).model_dump(mode="json")
    except ValueError as exc:
        raise NotFoundError(
            "未知模板", details={"name": name, "allowed": list(TEMPLATE_NAMES)}
        ) from exc


@app.post("/v1/validate")
async def validate(body: ProblemIn) -> dict:
    return validate_problem(body.problem).model_dump(mode="json")


@app.post("/v1/conflict")
async def conflict(body: ProblemIn) -> dict:
    url = f"{get_settings().solver_url}/v1/solve-now"

    def solve_once(candidate: ScheduleProblem) -> bool:
        try:
            resp = httpx.post(
                url,
                json={"problem": candidate.model_dump(mode="json"), "time_limit_s": 3},
                timeout=30.0,
            )
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise SsaError(
                "求解服务不可用", details={"url": url, "error": type(exc).__name__}
            ) from exc
        status = resp.json().get("status")
        if status in {"optimal", "feasible"}:
            return True
        if status == "infeasible":
            return False
        if status == "timeout":
            raise JobTimeoutError(
                "求解超时，未能完成冲突定位", details={"stage": "conflict_localize"}
            )
        raise SsaError("求解服务返回未知状态", details={"status": status})

    return await asyncio.to_thread(localize, body.problem, solve_once)
