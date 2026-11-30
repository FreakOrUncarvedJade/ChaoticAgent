from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from httpx import ASGITransport

from common.db import get_session as db_dep
from common.ids import new_id
from common.models import ArtifactVersion, AutoScheduleRun, ReviewEvent, SchedulePeriod, User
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


async def _seed(session):
    base = datetime(2026, 11, 30, 8, 0, tzinfo=UTC)
    session.add_all(
        [
            ArtifactVersion(
                id="ver_1",
                session_id="ses_1",
                version=1,
                kind="schedule",
                payload={},
                actor="admin",
                created_at=base,
            ),
            ArtifactVersion(
                id="ver_2",
                session_id="ses_2",
                version=1,
                kind="schedule",
                payload={},
                actor="admin",
                created_at=base + timedelta(hours=1),
            ),
            ReviewEvent(
                id="rev_1",
                session_id="ses_1",
                gate="constraints",
                decision="approve",
                actor="admin",
                created_at=base,
            ),
            ReviewEvent(
                id="rev_2",
                session_id="ses_2",
                gate="result",
                decision="reject",
                comment="覆盖不足",
                actor="admin",
                created_at=base + timedelta(hours=1),
            ),
            AutoScheduleRun(
                id="run_1",
                team_id="team_x",
                period_start=date(2026, 12, 1),
                days=7,
                session_id="ses_2",
                status="failed",
                message="no employees",
                created_at=base + timedelta(hours=2),
            ),
            SchedulePeriod(
                id="plan_a:2026-11-24",
                plan_id="plan_a",
                period_start=date(2026, 11, 24),
                period_end=date(2026, 11, 30),
                session_id="ses_1",
                history_used={},
                source={},
                published_version=1,
                published_at=base,
            ),
            SchedulePeriod(
                id="plan_a:2026-12-01",
                plan_id="plan_a",
                period_start=date(2026, 12, 1),
                period_end=date(2026, 12, 7),
                session_id="ses_2",
                history_used={},
                source={},
            ),
        ]
    )
    await session.commit()


async def test_overview_requires_login(session):
    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        assert (await c.get("/v1/audit/overview")).status_code == 401
    app.dependency_overrides.clear()


async def test_overview_requires_admin(client, monkeypatch):
    from common.config import get_settings

    monkeypatch.setattr(get_settings(), "admin_username", "someone-else")
    assert (await client.get("/v1/audit/overview")).status_code == 403


async def test_overview_aggregates_and_orders(client, session):
    await _seed(session)
    resp = await client.get("/v1/audit/overview?limit=1")
    assert resp.status_code == 200
    body = resp.json()
    assert body["summary"] == {
        "versions": 2,
        "reviews": 2,
        "approved": 1,
        "rejected": 1,
        "auto_runs": 1,
        "auto_failed": 1,
        "published_periods": 1,
    }
    assert [row["session_id"] for row in body["versions"]] == ["ses_2"]
    assert body["reviews"][0]["decision"] == "reject"
    assert body["reviews"][0]["comment"] == "覆盖不足"
    assert body["auto_runs"][0]["status"] == "failed"
    assert body["auto_runs"][0]["period_start"] == "2026-12-01"


async def test_overview_rejects_invalid_limit(client):
    assert (await client.get("/v1/audit/overview?limit=0")).status_code == 422