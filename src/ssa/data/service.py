from typing import Annotated

from fastapi import Depends, FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from ssa.common.db import get_session
from ssa.common.errors import SsaError
from ssa.common.logging import setup_logging
from ssa.constraints.dsl.templates import TEMPLATE_NAMES, load_template
from ssa.data.repository import get_scenario, list_scenarios, save_scenario, seed_scenarios

setup_logging()
app = FastAPI(title="SSA Data Service", version="0.1.0")


@app.exception_handler(SsaError)
async def _ssa_error_handler(_request, exc: SsaError) -> JSONResponse:
    return JSONResponse(status_code=exc.http_status, content=exc.to_payload())


class ScenarioIn(BaseModel):
    name: str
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
    sc = await save_scenario(session, name=body.name, template=body.template, payload=body.payload)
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
    scenarios_seeded = await seed_scenarios(session)
    return {"created": len(scenarios_seeded)}
