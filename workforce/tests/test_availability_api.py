import httpx
import pytest
from httpx import ASGITransport

from workforce.auth import Identity, get_identity
from workforce.db import get_session as db_dep
from workforce.main import app
from workforce.models import Employee, Team, TeamManager


@pytest.fixture
async def client(session):
    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    app.dependency_overrides[get_identity] = lambda: Identity("usr_admin", "admin", True)
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


async def _employee(client) -> str:
    team = await client.post("/workforce/api/teams", json={"name": "A店"})
    team_id = team.json()["id"]
    emp = await client.post(
        "/workforce/api/employees",
        json={"team_id": team_id, "employee_no": "E001", "display_name": "张三"},
    )
    return emp.json()["id"]


async def test_create_and_list_availability(client):
    employee_id = await _employee(client)
    created = await client.post(
        "/workforce/api/availability",
        json={
            "employee_id": employee_id,
            "start_date": "2026-12-08",
            "end_date": "2026-12-08",
            "start_time": "09:00",
            "end_time": "13:00",
            "kind": "unavailable",
            "note": "上课",
        },
    )
    assert created.status_code == 201
    listed = await client.get(
        "/workforce/api/availability",
        params={"employee_id": employee_id, "start": "2026-12-01", "end": "2026-12-31"},
    )
    assert listed.status_code == 200
    assert len(listed.json()["items"]) == 1


async def _seed(session, *, user_id=None, manager_id=None) -> str:
    session.add(Team(id="t1", name="A店"))
    session.add(
        Employee(id="emp1", user_id=user_id, team_id="t1", employee_no="E1", display_name="张三")
    )
    if manager_id is not None:
        session.add(TeamManager(team_id="t1", user_id=manager_id))
    await session.commit()
    return "emp1"


def _body(employee_id: str) -> dict:
    return {
        "employee_id": employee_id,
        "start_date": "2026-12-08",
        "end_date": "2026-12-08",
        "start_time": "09:00",
        "end_time": "13:00",
        "kind": "preferred",
        "note": "家教",
    }


async def test_employee_self_service_and_cancel(client, session):
    employee_id = await _seed(session, user_id="u1")
    app.dependency_overrides[get_identity] = lambda: Identity("u1", "E1", False)

    created = await client.post("/workforce/api/availability", json=_body(employee_id))
    assert created.status_code == 201
    record = created.json()
    assert record["kind"] == "preferred"
    assert record["status"] == "active"
    assert (record["start_time"], record["end_time"]) == ("09:00", "13:00")

    cancelled = await client.post(f"/workforce/api/availability/{record['id']}/cancel")
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"

    repeated = await client.post(f"/workforce/api/availability/{record['id']}/cancel")
    assert repeated.status_code == 200
    assert repeated.json()["status"] == "cancelled"


async def test_outsider_cannot_manage(client, session):
    employee_id = await _seed(session)
    app.dependency_overrides[get_identity] = lambda: Identity("u2", "E2", False)

    denied = await client.post("/workforce/api/availability", json=_body(employee_id))
    assert denied.status_code == 404
    unknown = await client.post("/workforce/api/availability/av_missing/cancel")
    assert unknown.status_code == 404


async def test_team_manager_can_manage(client, session):
    employee_id = await _seed(session, manager_id="mgr1")
    app.dependency_overrides[get_identity] = lambda: Identity("mgr1", "mgr", False)

    created = await client.post("/workforce/api/availability", json=_body(employee_id))
    assert created.status_code == 201


async def test_time_must_be_half_hour_grid(client):
    employee_id = await _employee(client)
    resp = await client.post(
        "/workforce/api/availability",
        json={
            "employee_id": employee_id,
            "start_date": "2026-12-08",
            "end_date": "2026-12-08",
            "start_time": "09:10",
            "end_time": "13:00",
            "kind": "unavailable",
        },
    )
    assert resp.status_code == 422
