import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy import select

from workforce.auth import Identity, get_identity
from workforce.db import get_session as db_dep
from workforce.main import app
from workforce.models import AuditLog, Team, TeamManager


@pytest.fixture
async def client(session):
    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    app.dependency_overrides[get_identity] = lambda: Identity("u1", "E1", False)
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


async def _team(session):
    session.add(Team(id="t1", name="A店"))
    session.add(TeamManager(team_id="t1", user_id="u1"))
    await session.commit()


async def test_create_and_list_note(client, session):
    await _team(session)
    resp = await client.post(
        "/workforce/api/assistant/notes",
        json={
            "team_id": "t1",
            "kind": "handover",
            "note_date": "2026-11-28",
            "shift_id": "late",
            "content": {"summary": "正常交接"},
            "status": "final",
        },
    )
    assert resp.status_code == 201
    note_id = resp.json()["id"]

    listed = await client.get("/workforce/api/assistant/notes?team_id=t1&kind=handover")
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()["items"]] == [note_id]

    audits = (await session.scalars(select(AuditLog))).all()
    assert ("assistant.note_saved", note_id) in [(row.action, row.entity_id) for row in audits]


async def test_unmanaged_team_is_404(client, session):
    session.add(Team(id="t2", name="B店"))
    await session.commit()
    resp = await client.get("/workforce/api/assistant/notes?team_id=t2")
    assert resp.status_code == 404


async def test_invalid_kind_is_422(client, session):
    await _team(session)
    resp = await client.post(
        "/workforce/api/assistant/notes",
        json={"team_id": "t1", "kind": "other", "note_date": "2026-11-28", "content": {}},
    )
    assert resp.status_code == 422
