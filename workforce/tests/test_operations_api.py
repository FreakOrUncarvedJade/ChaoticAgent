from datetime import date

import httpx
import pytest
from httpx import ASGITransport

from workforce.auth import Identity, get_identity
from workforce.db import get_session as db_dep
from workforce.main import app
from workforce.models import Confirmation, Employee, Publication, Team, TeamManager


@pytest.fixture
async def client(session):
    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    app.dependency_overrides[get_identity] = lambda: Identity("usr_admin", "admin", True)
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


@pytest.fixture
def as_identity():
    def _apply(identity: Identity) -> None:
        app.dependency_overrides[get_identity] = lambda: identity

    return _apply


async def _seed(session):
    session.add(Team(id="t1", name="A店"))
    session.add(Team(id="t2", name="B店"))
    session.add(Team(id="t3", name="停用店", active=False))
    session.add(TeamManager(team_id="t1", user_id="u_mgr"))
    session.add(
        Publication(
            id="pub_t1",
            team_id="t1",
            session_id="s1",
            version=2,
            period_start=date(2026, 12, 7),
            days=7,
            status="published",
            result_hash="h1",
        )
    )
    session.add(
        Publication(
            id="pub_t1_old",
            team_id="t1",
            session_id="s0",
            version=1,
            period_start=date(2026, 12, 7),
            days=7,
            status="superseded",
            result_hash="h0",
        )
    )
    session.add(
        Publication(
            id="pub_t2",
            team_id="t2",
            session_id="s2",
            version=1,
            period_start=date(2026, 12, 7),
            days=7,
            status="published",
            result_hash="h2",
        )
    )
    session.add(Employee(id="e1", team_id="t1", employee_no="E1", display_name="张三"))
    session.add(Employee(id="e2", team_id="t1", employee_no="E2", display_name="李四"))
    session.add(Employee(id="e3", team_id="t2", employee_no="E3", display_name="王五"))
    session.add(Employee(id="e4", team_id="t2", employee_no="E4", display_name="赵六"))
    for pub, emp, status in [
        ("pub_t1", "e1", "pending"),
        ("pub_t1", "e2", "confirmed"),
        ("pub_t2", "e3", "declined"),
        ("pub_t2", "e4", "declined"),
    ]:
        session.add(Confirmation(publication_id=pub, employee_id=emp, status=status))
    await session.commit()


async def test_manager_summary_only_managed_active_teams(client, session, as_identity):
    await _seed(session)
    as_identity(Identity("u_mgr", "mgr", False))
    resp = await client.get("/workforce/api/operations/summary")
    assert resp.status_code == 200
    body = resp.json()
    assert [item["team_id"] for item in body["items"]] == ["t1"]
    assert body["items"][0]["publication"]["version"] == 2
    assert body["items"][0]["counts"] == {
        "pending": 1,
        "confirmed": 1,
        "declined": 0,
        "total": 2,
    }


async def test_admin_summary_sorted_by_action_needed(client, session):
    await _seed(session)
    resp = await client.get("/workforce/api/operations/summary")
    assert resp.status_code == 200
    assert [item["team_id"] for item in resp.json()["items"]] == ["t2", "t1"]


async def test_summary_employee_forbidden(client, session, as_identity):
    await _seed(session)
    as_identity(Identity("u_emp", "E9", False))
    resp = await client.get("/workforce/api/operations/summary")
    assert resp.status_code == 403


async def test_summary_without_publication_is_empty(client, session):
    session.add(Team(id="t9", name="新店"))
    await session.commit()
    resp = await client.get("/workforce/api/operations/summary")
    assert resp.status_code == 200
    item = resp.json()["items"][0]
    assert item["publication"] is None
    assert item["counts"] == {"pending": 0, "confirmed": 0, "declined": 0, "total": 0}


async def test_summary_ignores_superseded(client, session):
    await _seed(session)
    session.add(Confirmation(publication_id="pub_t1_old", employee_id="e1", status="pending"))
    await session.commit()
    resp = await client.get("/workforce/api/operations/summary")
    t1 = next(item for item in resp.json()["items"] if item["team_id"] == "t1")
    assert t1["counts"]["total"] == 2
