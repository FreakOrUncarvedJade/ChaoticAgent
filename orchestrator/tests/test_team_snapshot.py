import httpx
import pytest
import respx
from httpx import ASGITransport

from common.config import get_settings
from common.db import get_session as db_dep
from common.models import ScheduleSession
from orchestrator.service import app


@pytest.fixture
async def client(session):
    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


async def test_team_snapshot_replaces_employees(client, session, monkeypatch):
    monkeypatch.setattr(get_settings(), "workforce_url", "http://wf")
    monkeypatch.setattr(get_settings(), "service_token", "test-token")
    with respx.mock:
        route = respx.get("http://wf/internal/snapshot").mock(
            return_value=httpx.Response(
                200,
                json={
                    "employees": [
                        {
                            "id": "emp_1",
                            "skills": ["cashier"],
                            "attributes": {},
                            "hourly_cost": 20,
                            "max_weekly_hours": 40,
                            "unavailable": ["2026-12-08"],
                            "preferences": {"wanted_dates": ["2026-12-09"]},
                        }
                    ]
                },
            )
        )
        resp = await client.post(
            "/v1/sessions",
            json={"requirement_text": "按团队排班", "team_id": "t1", "template": "call_center"},
        )
    assert resp.status_code == 202
    request = route.calls.last.request
    assert request.headers["X-SSA-Service-Token"] == "test-token"
    assert request.url.params["team_id"] == "t1"
    assert request.url.params["start"] == "2026-12-07"
    assert request.url.params["days"] == "7"
    record = await session.get(ScheduleSession, resp.json()["session_id"])
    assert record is not None
    employees = record.base_problem["employees"]
    # 模板 roster 已被团队快照整体替换：只剩 mock 返回的一名员工
    assert [item["id"] for item in employees] == ["emp_1"]
    assert employees[0]["unavailable"] == ["2026-12-08"]
    assert employees[0]["preferences"]["wanted_dates"] == ["2026-12-09"]


async def test_team_without_template_identity_is_rejected(client, monkeypatch):
    # 校验回归时不得静默回退到真实 workforce：配好地址让任何越界调用直接失败
    monkeypatch.setattr(get_settings(), "workforce_url", "http://wf")
    resp = await client.post(
        "/v1/sessions",
        json={"requirement_text": "按团队排班", "team_id": "t1"},
    )
    assert resp.status_code == 422
    assert resp.json()["code"] == "validation_error"


async def test_empty_team_id_is_rejected(client):
    resp = await client.post(
        "/v1/sessions",
        json={"requirement_text": "按团队排班", "team_id": "", "template": "call_center"},
    )
    assert resp.status_code == 422
    assert resp.json()["code"] == "validation_error"


async def test_empty_snapshot_roster_is_rejected(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "workforce_url", "http://wf")
    monkeypatch.setattr(get_settings(), "service_token", "test-token")
    with respx.mock:
        respx.get("http://wf/internal/snapshot").mock(
            return_value=httpx.Response(200, json={"employees": []})
        )
        resp = await client.post(
            "/v1/sessions",
            json={"requirement_text": "按团队排班", "team_id": "t1", "template": "call_center"},
        )
    assert resp.status_code == 422
    assert resp.json()["code"] == "validation_error"


async def test_workforce_down_returns_503(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "workforce_url", "http://wf")
    monkeypatch.setattr(get_settings(), "service_token", "tok")
    with respx.mock:
        respx.get("http://wf/internal/snapshot").mock(side_effect=httpx.ConnectError("down"))
        resp = await client.post(
            "/v1/sessions",
            json={"requirement_text": "按团队排班", "team_id": "t1", "template": "call_center"},
        )
    assert resp.status_code == 503
    assert resp.json()["code"] == "workforce_unavailable"
