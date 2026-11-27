import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy import select

from workforce.auth import Identity, get_identity
from workforce.db import get_session as db_dep
from workforce.main import app
from workforce.models import CalendarToken, Employee, Team, TeamManager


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
    session.add(Employee(id="e1", user_id="u1", team_id="t1", employee_no="E1", display_name="张三"))
    session.add(TeamManager(team_id="t1", user_id="u_mgr"))
    await session.commit()


async def test_employee_calendar_url_is_created_once(client, session, as_identity):
    await _seed(session)
    as_identity(Identity("u1", "E1", False))
    first = await client.get("/workforce/api/me/calendar")
    second = await client.get("/workforce/api/me/calendar")
    assert first.status_code == 200
    assert first.json()["url"].startswith("/workforce-api/calendar/")
    assert first.json()["url"] == second.json()["url"]
    assert len((await session.scalars(select(CalendarToken))).all()) == 1


async def test_calendar_requires_employee(client, session, as_identity):
    await _seed(session)
    as_identity(Identity("u_mgr", "mgr", False))
    assert (await client.get("/workforce/api/me/calendar")).status_code == 404


async def test_reset_invalidates_old_token(client, session, as_identity):
    await _seed(session)
    as_identity(Identity("u1", "E1", False))
    old = (await client.get("/workforce/api/me/calendar")).json()["url"]
    old_token = old.rsplit("/", 1)[-1].removesuffix(".ics")
    as_identity(Identity("u_mgr", "mgr", False))
    reset = await client.post("/workforce/api/employees/e1/calendar-token/reset")
    assert reset.status_code == 200
    assert reset.json()["url"] != old
    row = await session.get(CalendarToken, "e1")
    assert row.token != old_token


async def test_reset_other_team_is_404(client, session, as_identity):
    await _seed(session)
    as_identity(Identity("u_other", "other", False))
    assert (
        await client.post("/workforce/api/employees/e1/calendar-token/reset")
    ).status_code == 404
