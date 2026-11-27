import httpx
import pytest
from httpx import ASGITransport

from common.db import get_session as db_dep
from common.ids import new_id
from common.models import ScheduleSession, User
from common.security import hash_password
from orchestrator import auth
from orchestrator.service import app

PASSWORD = "secret-pass"


@pytest.fixture
async def client(session):
    user = User(id=new_id("usr_"), username="admin", password_hash=hash_password(PASSWORD))
    session.add(user)
    await session.commit()

    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    auth.reset_login_rate_limit()
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        assert (
            await c.post("/v1/auth/login", json={"username": "admin", "password": PASSWORD})
        ).status_code == 204
        yield c
    app.dependency_overrides.clear()
    auth.reset_login_rate_limit()


async def _payload(client: httpx.AsyncClient) -> dict:
    return (await client.get("/v1/templates/call_center")).json()["payload"]


async def test_confirmed_problem_starts_without_parse(client, session):
    payload = await _payload(client)
    resp = await client.post(
        "/v1/sessions",
        json={
            "requirement_text": "AI 生成模板",
            "problem": payload,
            "problem_confirmed": True,
        },
    )
    assert resp.status_code in {200, 201, 202}
    session_id = resp.json()["session_id"]
    record = await session.get(ScheduleSession, session_id)
    assert record is not None
    assert record.base_problem["shifts"] == payload["shifts"]


async def test_confirmed_problem_requires_problem(client):
    resp = await client.post(
        "/v1/sessions",
        json={"requirement_text": "AI 生成模板", "problem_confirmed": True},
    )
    assert resp.status_code == 422


async def test_confirmed_problem_rejects_template_id(client):
    payload = await _payload(client)
    resp = await client.post(
        "/v1/sessions",
        json={
            "requirement_text": "AI 生成模板",
            "problem": payload,
            "problem_confirmed": True,
            "template_id": "tpl_x",
        },
    )
    assert resp.status_code == 422


async def test_confirmed_problem_rejects_invalid_payload(client):
    resp = await client.post(
        "/v1/sessions",
        json={
            "requirement_text": "AI 生成模板",
            "problem": {"horizon": {"start": "2026-12-07", "days": 7}, "shifts": "bad"},
            "problem_confirmed": True,
        },
    )
    assert resp.status_code == 422


def test_confirmed_problem_skips_parse_and_constraint_gate():
    from orchestrator.pipeline import _route_after_intake, _route_after_validate

    assert _route_after_intake({"problem_confirmed": True}) == "validate"
    assert _route_after_intake({"problem_confirmed": False}) == "parse"
    assert (
        _route_after_validate({"validation": {"ok": True}, "problem_confirmed": True}) == "solve"
    )
    assert (
        _route_after_validate({"validation": {"ok": True}, "problem_confirmed": False})
        == "gate_constraints"
    )
