import copy

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker

from ssa.common.db import get_session
from ssa.data.service import app

PAYLOAD = {
    "version": "1.0",
    "template": "call_center",
    "horizon": {"start": "2026-12-07", "days": 7},
    "shifts": [{"id": "morning", "start": "08:00", "end": "16:00", "demand": 1}],
    "employees": [{"id": "E01", "skills": ["L1"]}],
    "constraints": [],
}


@pytest.fixture
async def client(engine):
    maker = async_sessionmaker(engine, expire_on_commit=False)

    async def _override():
        async with maker() as session:
            yield session

    app.dependency_overrides[get_session] = _override
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.clear()


async def test_create_scenario_and_read_detail(client):
    resp = await client.post("/v1/scenarios", json={"name": "demo", "template": "call_center", "payload": PAYLOAD})
    assert resp.status_code == 201
    scenario_id = resp.json()["scenario_id"]

    detail = await client.get(f"/v1/scenarios/{scenario_id}")
    assert detail.status_code == 200
    assert detail.json()["payload"]["horizon"]["days"] == 7


async def test_unknown_template_is_rejected(client):
    payload = copy.deepcopy(PAYLOAD)
    resp = await client.post("/v1/scenarios", json={"name": "x", "template": "unknown", "payload": payload})
    assert resp.status_code == 422
    assert resp.json()["code"] == "validation_error"


async def test_invalid_payload_is_rejected(client):
    payload = copy.deepcopy(PAYLOAD)
    payload.pop("shifts")
    resp = await client.post("/v1/scenarios", json={"name": "y", "template": "call_center", "payload": payload})
    assert resp.status_code == 422
    assert resp.json()["code"] == "validation_error"


async def test_payload_template_mismatch_is_rejected(client):
    payload = copy.deepcopy(PAYLOAD)
    resp = await client.post("/v1/scenarios", json={"name": "z", "template": "hospital", "payload": payload})
    assert resp.status_code == 422
    assert resp.json()["code"] == "validation_error"


async def test_missing_name_returns_unified_error_body(client):
    resp = await client.post("/v1/scenarios", json={"template": "call_center", "payload": PAYLOAD})
    assert resp.status_code == 422
    body = resp.json()
    assert body["code"] == "validation_error"
    assert "detail" not in body
