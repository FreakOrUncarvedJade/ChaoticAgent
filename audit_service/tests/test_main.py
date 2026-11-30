import httpx
from httpx import ASGITransport

from audit_service.main import app
from common.config import get_settings
from common.db import get_session as db_dep


async def test_healthz_requires_service_token(session, monkeypatch):
    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    monkeypatch.setattr(get_settings(), "service_token", "tok")
    try:
        async with httpx.AsyncClient(
            transport=ASGITransport(app=app), base_url="http://audit"
        ) as client:
            assert (await client.get("/healthz")).status_code == 401
            resp = await client.get("/healthz", headers={"X-SSA-Service-Token": "tok"})
            assert resp.status_code == 200
            body = resp.json()
            assert body["status"] == "ok"
            assert body["service"] == "audit"
            assert body["pending"] == 0
            assert body["worker"] == "stopped"
    finally:
        app.dependency_overrides.clear()
