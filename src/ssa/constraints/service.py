import asyncio
import time

import httpx
from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ssa.common.config import get_settings
from ssa.common.errors import JobTimeoutError, NotFoundError, SsaError
from ssa.common.logging import setup_logging
from ssa.constraints.conflict import localize
from ssa.constraints.dsl.models import ScheduleProblem
from ssa.constraints.dsl.templates import TEMPLATE_NAMES, load_template
from ssa.constraints.policy.citations import attach_citations, verify_citations
from ssa.constraints.policy.retriever import search
from ssa.constraints.validators.semantics import validate_problem

setup_logging()
app = FastAPI(title="SSA Constraint Service", version="0.1.0")


CONFLICT_TOTAL_BUDGET_S = 90.0
SOLVER_CALL_TIMEOUT_S = 30.0
SOLVER_TIME_LIMIT_S = 3.0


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

    def _localize() -> dict:
        # 整个定位过程有总预算，避免 max_checks 次调用叠加后无限拖长；
        # 用同一个 Client 复用连接，逐次请求只有剩余预算可用。
        deadline = time.monotonic() + CONFLICT_TOTAL_BUDGET_S
        with httpx.Client(timeout=SOLVER_CALL_TIMEOUT_S) as client:

            def solve_once(candidate: ScheduleProblem) -> bool:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise JobTimeoutError(
                        "冲突定位超时，请缩小问题范围后重试",
                        details={"stage": "conflict_localize", "budget_s": CONFLICT_TOTAL_BUDGET_S},
                    )
                try:
                    resp = client.post(
                        url,
                        json={
                            "problem": candidate.model_dump(mode="json"),
                            "time_limit_s": SOLVER_TIME_LIMIT_S,
                        },
                        timeout=min(SOLVER_CALL_TIMEOUT_S, remaining),
                    )
                    resp.raise_for_status()
                except httpx.TimeoutException as exc:
                    raise JobTimeoutError(
                        "求解服务响应超时，未能完成冲突定位",
                        details={"stage": "conflict_localize"},
                    ) from exc
                except httpx.HTTPError as exc:
                    raise SsaError(
                        "求解服务不可用", details={"error": type(exc).__name__}
                    ) from exc
                try:
                    payload = resp.json()
                except ValueError as exc:
                    raise SsaError(
                        "求解服务返回非法响应", details={"reason": "invalid_json"}
                    ) from exc
                if not isinstance(payload, dict):
                    raise SsaError("求解服务返回非法响应", details={"reason": "not_an_object"})
                status = payload.get("status")
                if status in {"optimal", "feasible"}:
                    return True
                if status == "infeasible":
                    return False
                if status == "timeout":
                    raise JobTimeoutError(
                        "求解超时，未能完成冲突定位", details={"stage": "conflict_localize"}
                    )
                raise SsaError("求解服务返回未知状态", details={"status": status})

            return localize(body.problem, solve_once)

    return await asyncio.to_thread(_localize)


class SearchIn(BaseModel):
    query: str
    top_k: int = Field(default=3, ge=1)
    tags: list[str] | None = None


class CitationsIn(BaseModel):
    problem: ScheduleProblem
    enabled: bool | None = None


class VerifyIn(BaseModel):
    problem: ScheduleProblem
    citations: dict[int, list[str]]


@app.post("/v1/policy/search")
async def policy_search(body: SearchIn) -> dict:
    return {"hits": search(body.query, top_k=body.top_k, tags=body.tags)}


@app.post("/v1/policy/citations")
async def policy_citations(body: CitationsIn) -> dict:
    enabled = body.enabled if body.enabled is not None else get_settings().rag_enabled
    if not enabled:
        return {"enabled": False, "citations": {}}
    return {"enabled": True, "citations": attach_citations(body.problem)}


@app.post("/v1/policy/verify")
async def policy_verify(body: VerifyIn) -> dict:
    return verify_citations(body.problem, body.citations)
