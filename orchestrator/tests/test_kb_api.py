import json

import httpx
import pytest
import respx
from httpx import ASGITransport

from common.config import get_settings
from common.db import get_session as db_dep
from common.ids import new_id
from common.models import User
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


@pytest.fixture(autouse=True)
def kb_settings(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "kb_url", "http://kb")
    monkeypatch.setattr(settings, "service_token", "tok")


async def test_kb_requires_login(session):
    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        assert (await c.get("/v1/kb/status")).status_code == 401
    app.dependency_overrides.clear()


async def test_kb_requires_admin(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "admin_username", "someone-else")
    resp = await client.get("/v1/kb/status")
    assert resp.status_code == 403


async def test_kb_not_configured_fails_loud(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "kb_url", "")
    resp = await client.get("/v1/kb/status")
    assert resp.status_code == 503
    assert resp.json()["code"] == "kb_not_configured"


@respx.mock
async def test_status_proxies_healthz(client):
    route = respx.get("http://kb/healthz").mock(
        return_value=httpx.Response(
            200,
            json={
                "status": "ok",
                "corpus_version": "abc12345",
                "semantic_available": True,
                "rerank_available": False,
                "chunks": 7,
            },
        )
    )
    resp = await client.get("/v1/kb/status")
    assert resp.status_code == 200
    assert resp.json()["corpus_version"] == "abc12345"
    assert route.calls.last.request.headers["X-SSA-Service-Token"] == "tok"


@respx.mock
async def test_upload_forwards_document(client):
    route = respx.post("http://kb/internal/kb/documents").mock(
        return_value=httpx.Response(
            200,
            json={
                "name": "sop.md",
                "chunks": 2,
                "corpus_version": "new",
                "semantic_available": True,
                "rerank_available": False,
            },
        )
    )
    resp = await client.post(
        "/v1/kb/documents", json={"name": "sop.md", "content": "# 制度\n\n## 一\n\n内容"}
    )
    assert resp.status_code == 200
    assert resp.json()["name"] == "sop.md"
    sent = route.calls.last.request
    payload = json.loads(sent.content)
    assert payload["name"] == "sop.md"
    assert payload["content"].startswith("# 制度")


@respx.mock
async def test_delete_encodes_name(client):
    route = respx.delete("http://kb/internal/kb/documents/%E5%AE%A2%E8%AF%89.md").mock(
        return_value=httpx.Response(
            200,
            json={
                "name": "客诉.md",
                "chunks": 0,
                "corpus_version": "empty",
                "semantic_available": False,
                "rerank_available": False,
            },
        )
    )
    resp = await client.delete("/v1/kb/documents/客诉.md")
    assert resp.status_code == 200
    assert route.called


@respx.mock
async def test_upstream_error_maps_to_502(client):
    respx.get("http://kb/healthz").mock(return_value=httpx.Response(500))
    resp = await client.get("/v1/kb/status")
    assert resp.status_code == 502
    assert resp.json()["code"] == "kb_upstream_error"