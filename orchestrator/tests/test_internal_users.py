import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy import select

from common.config import get_settings
from common.db import get_session as db_dep
from common.models import User
from common.security import verify_password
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


async def test_unconfigured_service_token_fails_closed(client):
    # Fixture patches the token to "test-token"; the test clears it to check the fail-closed path.
    get_settings().service_token = ""
    resp = await client.post(
        "/v1/internal/users",
        json={"username": "emp001"},
        headers={"X-SSA-Service-Token": "test-token"},
    )
    assert resp.status_code == 503
    assert resp.json()["code"] == "service_token_not_configured"


async def test_one_char_username_is_accepted(client):
    resp = await client.post(
        "/v1/internal/users",
        json={"username": "E1"},
        headers={"X-SSA-Service-Token": "test-token"},
    )
    assert resp.status_code == 201
    assert resp.json()["username"] == "E1"


async def test_create_employee_user_returns_temp_password_once(client, session):
    resp = await client.post(
        "/v1/internal/users",
        json={"username": "emp001"},
        headers={"X-SSA-Service-Token": "test-token"},
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["username"] == "emp001"
    assert len(body["temporary_password"]) >= 12

    row = await session.scalar(select(User).where(User.username == "emp001"))
    assert row is not None
    assert row.must_change_password is True
    assert verify_password(body["temporary_password"], row.password_hash) is True

    again = await client.post(
        "/v1/internal/users",
        json={"username": "emp001"},
        headers={"X-SSA-Service-Token": "test-token"},
    )
    assert again.status_code == 409
    assert again.json()["code"] == "username_exists"
