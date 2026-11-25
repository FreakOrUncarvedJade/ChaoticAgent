import httpx
import pytest
from httpx import ASGITransport

from ssa.constraints.dsl.templates import load_template
from ssa.solver.service import app
from ssa.solver.worker import run_once


@pytest.fixture
async def client(session):
    from ssa.common.db import get_session as db_dep

    async def _session_dep():
        yield session

    app.dependency_overrides[db_dep] = _session_dep
    transport = ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


async def test_submit_returns_202_and_job_completes(client, session):
    problem = load_template("call_center").model_dump(mode="json")
    resp = await client.post("/v1/solve-jobs", json={"problem": problem, "time_limit_s": 5})
    assert resp.status_code == 202
    job_id = resp.json()["job_id"]
    assert resp.json()["status"] == "pending"

    assert await run_once(session, "solve") is True
    status = (await client.get(f"/v1/solve-jobs/{job_id}")).json()
    assert status["status"] == "succeeded"
    assert status["progress"] == 100
    assert len(status["result"]["assignments"]) > 0


async def test_same_payload_returns_same_job(client, session):
    problem = load_template("call_center").model_dump(mode="json")
    first = await client.post("/v1/solve-jobs", json={"problem": problem})
    second = await client.post("/v1/solve-jobs", json={"problem": problem})
    assert first.json()["job_id"] == second.json()["job_id"]


async def test_infeasible_job_fails_with_code(client, session):
    problem = load_template("call_center").model_dump(mode="json")
    for shift in problem["shifts"]:
        shift["demand"] = 999
    resp = await client.post("/v1/solve-jobs", json={"problem": problem})
    job_id = resp.json()["job_id"]
    await run_once(session, "solve")
    body = (await client.get(f"/v1/solve-jobs/{job_id}")).json()
    assert body["status"] == "failed"
    assert body["error"]["code"] == "infeasible"
    assert body["error"]["details"]["status"] == "infeasible"


async def test_cancel_before_claim_skips_execution(client, session):
    problem = load_template("call_center").model_dump(mode="json")
    job_id = (await client.post("/v1/solve-jobs", json={"problem": problem})).json()["job_id"]
    assert (await client.post(f"/v1/solve-jobs/{job_id}/cancel")).status_code == 202
    assert await run_once(session, "solve") is False
    assert (await client.get(f"/v1/solve-jobs/{job_id}")).json()["status"] == "cancelled"


async def test_solve_now_is_synchronous(client):
    problem = load_template("call_center").model_dump(mode="json")
    resp = await client.post("/v1/solve-now", json={"problem": problem, "time_limit_s": 5})
    assert resp.status_code == 200
    assert resp.json()["status"] in {"optimal", "feasible"}
