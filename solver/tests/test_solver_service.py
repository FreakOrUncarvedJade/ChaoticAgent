import asyncio
import json
import time
from datetime import date

import httpx
import pytest
from httpx import ASGITransport

from constraints.dsl.templates import load_template
from solver.model import Assignment
from solver.service import app
from solver.solve import SolveResult
from solver.worker import run_once, run_solve_job


@pytest.fixture
async def client(session):
    from common.db import get_session as db_dep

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


async def test_job_payload_propagates_reference_and_symmetry(client, session, monkeypatch):
    captured = {}

    def _capture(_problem, **kwargs):
        captured.update(kwargs)
        return SolveResult(status="optimal", assignments=[])

    monkeypatch.setattr("solver.worker.solve", _capture)
    problem = load_template("call_center").model_dump(mode="json")
    resp = await client.post(
        "/v1/solve-jobs",
        json={
            "problem": problem,
            "reference": [{"employee_id": "E01", "date": "2026-12-07", "shift_id": "morning"}],
            "symmetry_breaking": True,
        },
    )
    job_id = resp.json()["job_id"]
    assert await run_once(session, "solve") is True
    assert captured["reference"] == [Assignment("E01", date(2026, 12, 7), "morning")]
    assert captured["symmetry_breaking"] is True
    assert (await client.get(f"/v1/solve-jobs/{job_id}")).json()["status"] == "succeeded"


async def _submit(client) -> str:
    problem = load_template("call_center").model_dump(mode="json")
    resp = await client.post("/v1/solve-jobs", json={"problem": problem, "time_limit_s": 5})
    return resp.json()["job_id"]


def _slow_solve(*_args, **_kwargs) -> SolveResult:
    cancel_check = _kwargs["cancel_check"]
    for _ in range(1000):
        if cancel_check():
            return SolveResult(status="cancelled")
        time.sleep(0.01)
    return SolveResult(status="timeout")


async def test_timeout_job_marks_timeout(client, session, monkeypatch):
    monkeypatch.setattr("solver.worker.solve", lambda *_a, **_k: SolveResult(status="timeout"))
    job_id = await _submit(client)
    assert await run_once(session, "solve") is True
    body = (await client.get(f"/v1/solve-jobs/{job_id}")).json()
    assert body["status"] == "timeout"


async def test_cancel_during_solve_marks_cancelled(client, session, monkeypatch):
    monkeypatch.setattr("solver.worker.solve", _slow_solve)
    job_id = await _submit(client)
    runner = asyncio.create_task(run_once(session, "solve"))
    await asyncio.sleep(0.2)
    assert (await client.post(f"/v1/solve-jobs/{job_id}/cancel")).status_code == 202
    assert await runner is True
    body = (await client.get(f"/v1/solve-jobs/{job_id}")).json()
    assert body["status"] == "cancelled"


async def test_shutdown_requeues_claimed_job(client, session, monkeypatch):
    monkeypatch.setattr("solver.worker.solve", _slow_solve)
    job_id = await _submit(client)
    runner = asyncio.create_task(run_solve_job(session, job_id))
    await asyncio.sleep(0.2)
    runner.cancel()
    with pytest.raises(asyncio.CancelledError):
        await runner
    body = (await client.get(f"/v1/solve-jobs/{job_id}")).json()
    assert body["status"] == "pending"
    assert body["progress"] == 0


async def test_solver_error_is_generic_and_does_not_leak(client, session, monkeypatch):
    def _boom(*_args, **_kwargs):
        raise RuntimeError("dsn=postgresql://user:secret@db/ssa")

    monkeypatch.setattr("solver.worker.solve", _boom)
    job_id = await _submit(client)
    assert await run_once(session, "solve") is True
    body = (await client.get(f"/v1/solve-jobs/{job_id}")).json()
    assert body["status"] == "failed"
    assert body["error"]["code"] == "solver_error"
    assert body["error"]["details"] == {"type": "RuntimeError"}
    assert "secret" not in json.dumps(body, ensure_ascii=False)


async def test_unknown_job_returns_404(client):
    resp = await client.get("/v1/solve-jobs/job_missing")
    assert resp.status_code == 404
    assert resp.json()["code"] == "not_found"


async def test_cancel_finished_job_returns_409(client):
    job_id = await _submit(client)
    assert (await client.post(f"/v1/solve-jobs/{job_id}/cancel")).status_code == 202
    resp = await client.post(f"/v1/solve-jobs/{job_id}/cancel")
    assert resp.status_code == 409
    assert resp.json()["code"] == "conflict"
