import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy import select

from workforce import employees_api
from workforce.auth import Identity, get_identity
from workforce.db import get_session as db_dep
from workforce.main import app
from workforce.models import AuditLog, Employee

ADMIN = Identity("usr_admin", "admin", True)


@pytest.fixture
async def client(session, monkeypatch):
    async def dep():
        yield session

    async def fake_create_user(username: str) -> dict:
        return {"user_id": "usr_emp1", "username": username, "temporary_password": "TempPass123456"}

    monkeypatch.setattr(employees_api, "create_user", fake_create_user)
    app.dependency_overrides[db_dep] = dep
    app.dependency_overrides[get_identity] = lambda: ADMIN
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


async def test_create_employee_and_invite(client, session):
    team = await client.post("/workforce/api/teams", json={"name": "A店"})
    team_id = team.json()["id"]
    created = await client.post(
        "/workforce/api/employees",
        json={
            "team_id": team_id,
            "employee_no": "E001",
            "display_name": "张三",
            "skills": ["cashier"],
            "attributes": {"门店": "A"},
            "hourly_cost": 22,
            "max_weekly_hours": 40,
        },
    )
    assert created.status_code == 201
    employee_id = created.json()["id"]
    assert created.json()["user_id"] is None

    invited = await client.post(f"/workforce/api/employees/{employee_id}/invite")
    assert invited.status_code == 200
    assert invited.json()["username"] == "E001"
    assert invited.json()["temporary_password"] == "TempPass123456"
    row = await session.get(Employee, employee_id)
    assert row.user_id == "usr_emp1"
    audits = (await session.scalars(select(AuditLog))).all()
    assert [(item.action, item.entity_id) for item in audits] == [
        ("employee.invite", employee_id)
    ]


async def test_duplicate_employee_no_conflicts(client):
    team = await client.post("/workforce/api/teams", json={"name": "A店"})
    team_id = team.json()["id"]
    body = {"team_id": team_id, "employee_no": "E001", "display_name": "张三"}
    assert (await client.post("/workforce/api/employees", json=body)).status_code == 201
    assert (await client.post("/workforce/api/employees", json=body)).status_code == 409


async def _create_employee(client) -> str:
    team = await client.post("/workforce/api/teams", json={"name": "A店"})
    created = await client.post(
        "/workforce/api/employees",
        json={"team_id": team.json()["id"], "employee_no": "E001", "display_name": "张三"},
    )
    assert created.status_code == 201
    return created.json()["id"]


async def test_patch_rejects_explicit_null(client):
    employee_id = await _create_employee(client)
    resp = await client.patch(
        f"/workforce/api/employees/{employee_id}", json={"display_name": None}
    )
    assert resp.status_code == 422


async def test_patch_updates_partial_field(client):
    employee_id = await _create_employee(client)
    resp = await client.patch(
        f"/workforce/api/employees/{employee_id}", json={"max_weekly_hours": 32}
    )
    assert resp.status_code == 200
    assert resp.json()["max_weekly_hours"] == 32
