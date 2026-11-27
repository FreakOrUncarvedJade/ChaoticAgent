import httpx
import pytest
from httpx import ASGITransport

from common.config import get_settings
from common.db import get_session as db_dep
from orchestrator.service import app


@pytest.fixture
async def client(session, monkeypatch):
    monkeypatch.setattr(get_settings(), "service_token", "test-token")

    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


async def test_internal_user_requires_service_token(client):
    resp = await client.post("/v1/internal/users", json={"username": "emp001"})
    assert resp.status_code == 401
    assert resp.json()["code"] == "service_token_invalid"


async def test_create_employee_user_returns_temp_password_once(client):
    resp = await client.post(
        "/v1/internal/users",
        json={"username": "emp001"},
        headers={"X-SSA-Service-Token": "test-token"},
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["username"] == "emp001"
    assert len(body["temporary_password"]) >= 12

    again = await client.post(
        "/v1/internal/users",
        json={"username": "emp001"},
        headers={"X-SSA-Service-Token": "test-token"},
    )
    assert again.status_code == 409
