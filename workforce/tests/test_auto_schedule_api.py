from datetime import date

import httpx
import pytest
from httpx import ASGITransport

from workforce.db import get_session as db_dep
from workforce.main import app
from workforce.models import Publication, Team

TOKEN = {"X-SSA-Service-Token": "test-token"}


@pytest.fixture
async def client(session, monkeypatch):
    from workforce import internal_api

    monkeypatch.setattr(internal_api.get_workforce_settings(), "service_token", "test-token")

    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


async def test_auto_schedule_returns_enabled_team_with_latest_problem(client, session):
    session.add(Team(id="t1", name="演示门店", auto_schedule_enabled=True, schedule_lead_days=2))
    session.add(Team(id="t2", name="未启用门店"))
    session.add(
        Publication(
            id="pub_old",
            team_id="t1",
            session_id="ses_old",
            version=1,
            period_start=date(2026, 11, 30),
            days=7,
            payload={"problem": {"shifts": [{"id": "day"}]}},
            result_hash="hash-old",
        )
    )
    session.add(
        Publication(
            id="pub_new",
            team_id="t1",
            session_id="ses_new",
            version=2,
            period_start=date(2026, 12, 7),
            days=7,
            payload={"problem": {"shifts": [{"id": "late"}]}},
            result_hash="hash-new",
        )
    )
    await session.commit()

    resp = await client.get("/internal/teams/auto-schedule", headers=TOKEN)

    assert resp.status_code == 200
    items = resp.json()["items"]
    assert [item["team_id"] for item in items] == ["t1"]
    assert items[0]["schedule_lead_days"] == 2
    assert items[0]["last_publication"]["period_start"] == "2026-12-07"
    assert items[0]["last_publication"]["problem"]["shifts"] == [{"id": "late"}]


async def test_auto_schedule_requires_service_token(client):
    resp = await client.get("/internal/teams/auto-schedule")
    assert resp.status_code == 401