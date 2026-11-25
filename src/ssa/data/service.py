from typing import Annotated

from fastapi import Depends, FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from ssa.common.db import get_session
from ssa.common.errors import SsaError, ValidationError
from ssa.common.logging import setup_logging
from ssa.constraints.dsl.models import ScheduleProblem
from ssa.constraints.dsl.templates import TEMPLATE_NAMES, load_template
from ssa.data.repository import get_scenario, list_scenarios, save_scenario, seed_scenarios

setup_logging()
app = FastAPI(title="SSA Data Service", version="0.1.0")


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


class ScenarioIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    template: str
    payload: dict


SessionDep = Annotated[AsyncSession, Depends(get_session)]


@app.get("/healthz")
async def healthz() -> dict:
    return {"status": "ok", "service": "data"}


@app.get("/v1/templates")
async def templates() -> dict:
    return {"templates": {name: load_template(name).model_dump(mode="json") for name in TEMPLATE_NAMES}}


@app.post("/v1/scenarios", status_code=201)
async def create_scenario(body: ScenarioIn, session: SessionDep) -> dict:
    if body.template not in TEMPLATE_NAMES:
        raise ValidationError(
            "未知模板", details={"template": body.template, "allowed": list(TEMPLATE_NAMES)}
        )
    try:
        problem = ScheduleProblem.model_validate(body.payload)
    except PydanticValidationError as exc:
        raise ValidationError(
            "场景 payload 不是合法的排班问题",
            details={"errors": exc.errors(include_url=False)},
        ) from exc
    if problem.template != body.template:
        raise ValidationError(
            "场景 payload 的模板与请求模板不一致",
            details={"template": body.template, "payload_template": problem.template},
        )
    sc = await save_scenario(
        session,
        name=body.name,
        template=body.template,
        payload=problem.model_dump(mode="json"),
    )
    return {"scenario_id": sc.id, "name": sc.name, "template": sc.template, "size": sc.size}


@app.get("/v1/scenarios")
async def scenarios(session: SessionDep, template: str | None = None) -> dict:
    rows = await list_scenarios(session, template)
    return {
        "items": [
            {"scenario_id": row.id, "name": row.name, "template": row.template, "size": row.size}
            for row in rows
        ]
    }


@app.get("/v1/scenarios/{scenario_id}")
async def scenario_detail(scenario_id: str, session: SessionDep) -> dict:
    sc = await get_scenario(session, scenario_id)
    return {"scenario_id": sc.id, "name": sc.name, "template": sc.template, "payload": sc.payload}


@app.post("/v1/seed")
async def seed(session: SessionDep) -> dict:
    before = len(await list_scenarios(session))
    rows = await seed_scenarios(session)
    return {"created": len(rows) - before, "total": len(rows)}
