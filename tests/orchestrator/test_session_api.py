import httpx
import pytest
from httpx import ASGITransport

from ssa.orchestrator.service import app


@pytest.fixture
async def client(session):
    from ssa.common.db import get_session as db_dep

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
