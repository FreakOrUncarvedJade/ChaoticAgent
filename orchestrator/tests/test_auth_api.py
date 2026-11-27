from datetime import UTC, datetime, timedelta

import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy import select

from common.config import get_settings
from common.db import get_session as db_dep
from common.ids import new_id
from common.models import User, UserSession
from common.security import hash_password, verify_password
from orchestrator import auth
from orchestrator.service import app

PASSWORD = "secret-pass"


@pytest.fixture
async def client(session):
    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    auth.reset_login_rate_limit()
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()
    auth.reset_login_rate_limit()


async def _create_user(session, username: str = "admin") -> User:
    user = User(id=new_id("usr_"), username=username, password_hash=hash_password(PASSWORD))
    session.add(user)
    await session.commit()
    return user


async def _login(client: httpx.AsyncClient, username: str = "admin", password: str = PASSWORD):
    return await client.post("/v1/auth/login", json={"username": username, "password": password})


async def test_login_sets_cookie_and_me_returns_user(client, session):
    await _create_user(session)
    resp = await _login(client)
    assert resp.status_code == 204
    assert resp.cookies.get("ssa_session")
    set_cookie = resp.headers["set-cookie"]
    assert "HttpOnly" in set_cookie
    assert "SameSite=lax" in set_cookie.replace("samesite", "SameSite")

    me = await client.get("/v1/auth/me")
    assert me.status_code == 200
    assert me.json()["username"] == "admin"


async def test_login_rejects_bad_password_and_unknown_user(client, session):
    await _create_user(session)
    assert (await _login(client, password="wrong")).status_code == 401
    assert (await _login(client, username="ghost")).status_code == 401


async def test_me_requires_session(client):
    resp = await client.get("/v1/auth/me")
    assert resp.status_code == 401
    assert resp.json()["detail"] == "not authenticated"


async def test_expired_session_is_rejected(client, session):
    await _create_user(session)
    assert (await _login(client)).status_code == 204
    row = await session.scalar(select(UserSession))
    row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    await session.commit()
    assert (await client.get("/v1/auth/me")).status_code == 401


async def test_logout_clears_session(client, session):
    await _create_user(session)
    assert (await _login(client)).status_code == 204
    resp = await client.post("/v1/auth/logout")
    assert resp.status_code == 204
    assert (await client.get("/v1/auth/me")).status_code == 401
    assert (await session.scalars(select(UserSession))).all() == []


async def test_change_password_keeps_current_session_and_drops_others(client, session):
    await _create_user(session)
    assert (await _login(client)).status_code == 204
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as other:
        assert (await _login(other)).status_code == 204
        assert (await other.get("/v1/auth/me")).status_code == 200

        bad = await client.post(
            "/v1/auth/password", json={"old_password": "wrong", "new_password": "new-secret-pass"}
        )
        assert bad.status_code == 400

        ok = await client.post(
            "/v1/auth/password", json={"old_password": PASSWORD, "new_password": "new-secret-pass"}
        )
        assert ok.status_code == 204

        assert (await other.get("/v1/auth/me")).status_code == 401
        assert (await client.get("/v1/auth/me")).status_code == 200

        assert (await _login(client, password=PASSWORD)).status_code == 401
        assert (await _login(client, password="new-secret-pass")).status_code == 204


async def test_login_is_rate_limited(client, session):
    await _create_user(session)
    for _ in range(10):
        assert (await _login(client, password="wrong")).status_code == 401
    assert (await _login(client, password="wrong")).status_code == 429


async def test_me_reports_admin_and_password_flag(client, session):
    user = await _create_user(session)
    user.must_change_password = True
    await session.commit()
    assert (await _login(client)).status_code == 204
    me = await client.get("/v1/auth/me")
    assert me.status_code == 200
    assert me.json()["is_admin"] is True
    assert me.json()["must_change_password"] is True
    blocked = await client.get("/v1/templates")
    assert blocked.status_code == 403
    assert blocked.json()["detail"] == "password_change_required"


async def test_change_password_clears_flag(client, session):
    user = await _create_user(session)
    user.must_change_password = True
    await session.commit()
    assert (await _login(client)).status_code == 204
    resp = await client.post(
        "/v1/auth/password",
        json={"old_password": PASSWORD, "new_password": "new-secret-pass"},
    )
    assert resp.status_code == 204
    me = await client.get("/v1/auth/me")
    assert me.json()["must_change_password"] is False


async def test_employee_cannot_change_llm_settings(client, session):
    await _create_user(session, username="emp001")
    assert (await _login(client, username="emp001")).status_code == 204
    resp = await client.get("/v1/settings/llm")
    assert resp.status_code == 403
    assert resp.json()["detail"] == "admin_required"


async def test_ensure_admin_creates_once(session):
    await auth.ensure_admin(session)
    users = (await session.scalars(select(User))).all()
    assert len(users) == 1
    assert users[0].username == get_settings().admin_username
    assert verify_password(get_settings().admin_password, users[0].password_hash)

    await auth.ensure_admin(session)
    assert len((await session.scalars(select(User))).all()) == 1
