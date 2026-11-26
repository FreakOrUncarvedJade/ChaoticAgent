import json

import httpx
import pytest
from httpx import ASGITransport

from common.jobs import create_job, fail_job, finish_job
from common.models import ScheduleSession
from orchestrator import service
from orchestrator.service import app


@pytest.fixture
async def client(session):
    from common.db import get_session as db_dep

    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


async def test_start_session_creates_job(client):
    resp = await client.post(
        "/v1/sessions",
        json={"requirement_text": "下周早班每班至少 3 人，夜班尽量平均", "template": "call_center"},
    )
    assert resp.status_code == 202
    body = resp.json()
    assert body["session_id"].startswith("ses_")
    assert body["job_id"].startswith("job_")


def test_attach_demand_curve_appends_interval_coverage():
    from constraints.dsl.templates import load_template

    problem = load_template("call_center")
    updated = service._attach_demand_curve(
        problem,
        [{"weekday": 0, "start": "00:00", "end": "00:30", "agents_required": 1}],
    )
    assert len(updated.demand_intervals) == 1
    assert len(updated.constraints) == len(problem.constraints) + 1
    assert updated.constraints[-1].params["source"] == "interval_demand"


async def test_start_session_persists_fairness_history(client, session):
    resp = await client.post(
        "/v1/sessions",
        json={
            "requirement_text": "夜班尽量平均",
            "template": "call_center",
            "fairness_history": {"E01": 3, "E02": 1},
        },
    )
    assert resp.status_code == 202
    record = await session.get(ScheduleSession, resp.json()["session_id"])
    fairness = [c for c in record.base_problem["constraints"] if c["type"] == "fairness"]
    assert fairness and fairness[0]["params"]["history"] == {"E01": 3, "E02": 1}


async def test_start_session_with_demand_curve_persists_intervals(client, session, monkeypatch):
    async def fake_fetch(arrival_scale: float) -> list[dict]:
        assert arrival_scale == 1.5
        return [{"weekday": 0, "start": "00:00", "end": "00:30", "agents_required": 2}]

    monkeypatch.setattr(service, "_fetch_demand_intervals", fake_fetch)
    resp = await client.post(
        "/v1/sessions",
        json={
            "requirement_text": "按真实需求曲线排班",
            "template": "call_center",
            "demand_curve": True,
            "arrival_scale": 1.5,
        },
    )
    assert resp.status_code == 202
    record = await session.get(ScheduleSession, resp.json()["session_id"])
    base = record.base_problem
    assert base["demand_intervals"][0]["agents_required"] == 2
    assert any(c["params"].get("source") == "interval_demand" for c in base["constraints"])


async def test_unknown_session_returns_404(client):
    resp = await client.get("/v1/sessions/ses_missing")
    assert resp.status_code == 404
    assert resp.json()["code"] == "not_found"


async def test_review_rejects_bad_decision(client):
    await client.post("/v1/sessions", json={"requirement_text": "x", "template": "call_center"})
    resp = await client.post(
        "/v1/sessions/ses_any/reviews",
        json={"review_id": "rv_x", "gate": "constraints", "decision": "maybe"},
    )
    assert resp.status_code == 409


async def test_review_clears_pending_gate(client, session):
    created = await client.post("/v1/sessions", json={"requirement_text": "x", "template": "call_center"})
    session_id = created.json()["session_id"]
    first_job_id = created.json()["job_id"]
    record = await session.get(ScheduleSession, session_id)
    record.pending_gate = {"gate": "constraints"}
    await session.commit()

    resp = await client.post(
        f"/v1/sessions/{session_id}/reviews",
        json={"review_id": "rv_clear", "gate": "constraints", "decision": "approve"},
    )
    assert resp.status_code == 202
    new_job_id = resp.json()["job_id"]

    detail = (await client.get(f"/v1/sessions/{session_id}")).json()
    assert detail["pending_gate"] is None
    refreshed = await session.get(ScheduleSession, session_id, populate_existing=True)
    assert refreshed.latest_job_id == new_job_id
    assert refreshed.latest_job_id != first_job_id


async def test_infeasible_job_error_details_surface_in_session(client, session):
    created = await client.post(
        "/v1/sessions", json={"requirement_text": "需求翻十倍", "template": "call_center"}
    )
    session_id = created.json()["session_id"]
    job_id = created.json()["job_id"]
    await fail_job(
        session,
        job_id,
        "infeasible",
        "约束不可行，无法生成排班",
        {"conflict_indices": [1, 3], "messages": ["覆盖不足"]},
    )

    detail = (await client.get(f"/v1/sessions/{session_id}")).json()
    assert detail["status"] == "failed"
    assert detail["error"]["code"] == "infeasible"
    assert detail["error"]["message"] == "约束不可行，无法生成排班"
    assert detail["error"]["details"]["conflict_indices"] == [1, 3]


async def test_sse_stream_ends_on_terminal_job(session, monkeypatch):
    async def fake_get_session():
        yield session

    monkeypatch.setattr(service, "get_session", fake_get_session)

    session.add(ScheduleSession(id="ses_sse", requirement_text="x", base_problem={}))
    job, _created = await create_job(
        session, kind="orchestrate", payload={"session_id": "ses_sse"}, session_id="ses_sse"
    )
    await finish_job(session, job.id, {"status": "published"})
    record = await session.get(ScheduleSession, "ses_sse", populate_existing=True)
    record.latest_job_id = job.id
    await session.commit()

    class _Request:
        async def is_disconnected(self) -> bool:
            return False

    stream = service._event_stream("ses_sse", _Request())
    first = await stream.__anext__()
    assert first.startswith("data: ")
    payload = json.loads(first.removeprefix("data: ").strip())
    assert payload["status"] == "succeeded"
    assert payload["progress"] == 100
    with pytest.raises(StopAsyncIteration):
        await stream.__anext__()
