import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy import select

from workforce.auth import Identity, get_identity
from workforce.db import get_session as db_dep
from workforce.main import app
from workforce.models import Team, TeamManager


@pytest.fixture
async def client(session):
    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    app.dependency_overrides[get_identity] = lambda: Identity("usr_admin", "admin", True)
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


async def test_admin_creates_team_and_assigns_manager(client, session):
    created = await client.post("/workforce/api/teams", json={"name": "A店"})
    assert created.status_code == 201
    team_id = created.json()["id"]

    assigned = await client.put(
        f"/workforce/api/teams/{team_id}/managers", json={"user_ids": ["usr_m1"]}
    )
    assert assigned.status_code == 200
    assert assigned.json()["managers"] == ["usr_m1"]
    assert await session.scalar(select(TeamManager)) is not None
    assert (await session.get(Team, team_id)).name == "A店"


async def test_duplicate_name_conflicts(client):
    await client.post("/workforce/api/teams", json={"name": "A店"})
    resp = await client.post("/workforce/api/teams", json={"name": "A店"})
    assert resp.status_code == 409


async def test_patch_rejects_explicit_null(client):
    created = await client.post("/workforce/api/teams", json={"name": "A店"})
    team_id = created.json()["id"]
    resp = await client.patch(f"/workforce/api/teams/{team_id}", json={"description": None})
    assert resp.status_code == 422


async def test_patch_updates_field(client):
    created = await client.post("/workforce/api/teams", json={"name": "A店"})
    team_id = created.json()["id"]
    resp = await client.patch(
        f"/workforce/api/teams/{team_id}", json={"description": "新描述", "active": False}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["description"] == "新描述"
    assert body["active"] is False


async def test_manager_cannot_patch_team_metadata(client, session):
    session.add(Team(id="t1", name="A店"))
    session.add(TeamManager(team_id="t1", user_id="usr_m1"))
    await session.commit()
    app.dependency_overrides[get_identity] = lambda: Identity("usr_m1", "m1", False)
    resp = await client.patch("/workforce/api/teams/t1", json={"description": "新描述"})
    assert resp.status_code == 404


async def test_manager_does_not_list_inactive_team(client, session):
    session.add(Team(id="t1", name="A店", active=False))
    session.add(TeamManager(team_id="t1", user_id="usr_m1"))
    await session.commit()
    app.dependency_overrides[get_identity] = lambda: Identity("usr_m1", "m1", False)
    resp = await client.get("/workforce/api/teams")
    assert resp.status_code == 200
    assert resp.json()["items"] == []


async def test_manager_sees_only_own_teams(client, session):
    session.add(Team(id="t1", name="A店"))
    session.add(Team(id="t2", name="B店"))
    session.add(TeamManager(team_id="t1", user_id="usr_m1"))
    await session.commit()
    app.dependency_overrides[get_identity] = lambda: Identity("usr_m1", "m1", False)
    resp = await client.get("/workforce/api/teams")
    assert resp.status_code == 200
    assert [item["id"] for item in resp.json()["items"]] == ["t1"]
