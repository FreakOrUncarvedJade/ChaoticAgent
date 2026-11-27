from datetime import date

import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy import select

from workforce.auth import Identity, get_identity
from workforce.db import get_session as db_dep
from workforce.main import app
from workforce.models import (
    Assignment,
    AuditLog,
    Confirmation,
    Employee,
    Notification,
    Publication,
    Team,
    TeamManager,
)

TOKEN = {"X-SSA-Service-Token": "test-token"}


@pytest.fixture
async def client(session, monkeypatch):
    from workforce import internal_api

    monkeypatch.setattr(internal_api.get_workforce_settings(), "service_token", "test-token")

    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    app.dependency_overrides[get_identity] = lambda: Identity("u1", "E1", False)
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


async def _published(session):
    session.add(Team(id="t1", name="A店"))
    session.add(Employee(id="emp_1", user_id="u1", team_id="t1", employee_no="E1", display_name="张三"))
    session.add(Publication(id="pub_1", team_id="t1", session_id="ses_1", version=1,
                            period_start=date(2026, 12, 7), days=7, payload={}, result_hash="h"))
    session.add(Assignment(id="as_1", publication_id="pub_1", employee_id="emp_1",
                           date=date(2026, 12, 7), shift_id="morning", start_time="08:00", end_time="16:00"))
    session.add(Confirmation(publication_id="pub_1", employee_id="emp_1"))
    await session.commit()


async def test_employee_sees_own_schedule_and_confirms(client, session):
    await _published(session)
    schedule = await client.get("/workforce/api/me/schedule")
    assert schedule.status_code == 200
    assert len(schedule.json()["assignments"]) == 1
    resp = await client.post(
        "/workforce/api/publications/pub_1/confirmations", json={"action": "confirm"}
    )
    assert resp.status_code == 200
    assert (await session.get(Confirmation, {"publication_id": "pub_1", "employee_id": "emp_1"})).status == "confirmed"
    audits = (await session.scalars(select(AuditLog))).all()
    assert [(row.action, row.entity_id) for row in audits] == [
        ("publication.confirm", "pub_1")
    ]


async def test_decline_requires_reason(client, session):
    await _published(session)
    resp = await client.post(
        "/workforce/api/publications/pub_1/confirmations",
        json={"action": "decline", "reason": ""},
    )
    assert resp.status_code == 422


async def test_decline_notifies_team_managers(client, session):
    await _published(session)
    session.add(TeamManager(team_id="t1", user_id="mgr_1"))
    await session.commit()
    resp = await client.post(
        "/workforce/api/publications/pub_1/confirmations",
        json={"action": "decline", "reason": "家里有事"},
    )
    assert resp.status_code == 200
    rows = (await session.scalars(select(Notification))).all()
    assert len(rows) == 1
    assert rows[0].user_id == "mgr_1"
    assert rows[0].type == "decline"
    assert "家里有事" in rows[0].body


async def test_employee_profile_returns_team(client, session):
    await _published(session)
    resp = await client.get("/workforce/api/me/profile")
    assert resp.status_code == 200
    assert resp.json() == {
        "role": "employee",
        "teams": [{"id": "t1", "name": "A店"}],
        "employee_id": "emp_1",
    }


async def test_profile_excludes_inactive_teams(client, session):
    session.add(Team(id="t1", name="A店", active=False))
    session.add(Team(id="t2", name="B店"))
    session.add(TeamManager(team_id="t1", user_id="u1"))
    session.add(TeamManager(team_id="t2", user_id="u1"))
    await session.commit()
    resp = await client.get("/workforce/api/me/profile")
    assert resp.status_code == 200
    assert resp.json()["role"] == "manager"
    assert [item["id"] for item in resp.json()["teams"]] == ["t2"]


async def test_manager_profile_lists_managed_teams(client, session):
    session.add(Team(id="t1", name="A店"))
    session.add(Team(id="t2", name="B店"))
    session.add(TeamManager(team_id="t1", user_id="u1"))
    await session.commit()
    resp = await client.get("/workforce/api/me/profile")
    assert resp.status_code == 200
    assert resp.json()["role"] == "manager"
    assert [item["id"] for item in resp.json()["teams"]] == ["t1"]
    assert resp.json()["employee_id"] is None


@pytest.mark.parametrize(
    "body",
    [{"action": "confirm"}, {"action": "decline", "reason": "家里有事"}],
)
async def test_cannot_respond_to_superseded_publication(client, session, body):
    await _published(session)
    session.add(TeamManager(team_id="t1", user_id="mgr_1"))
    publication = await session.get(Publication, "pub_1")
    publication.status = "superseded"
    await session.commit()
    resp = await client.post(
        "/workforce/api/publications/pub_1/confirmations", json=body
    )
    assert resp.status_code == 409
    assert resp.json()["detail"] == "publication_superseded"
    assert (await session.scalars(select(Notification))).all() == []
