from datetime import date

import httpx
import pytest
from httpx import ASGITransport

from workforce.db import get_session as db_dep
from workforce.main import app
from workforce.models import Availability, Employee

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


async def test_snapshot_requires_token(client):
    resp = await client.get("/internal/snapshot", params={"team_id": "t1", "start": "2026-12-07", "days": 7})
    assert resp.status_code == 401


async def test_snapshot_maps_unavailable_and_preferred(client, session):
    session.add(Employee(id="emp_1", user_id="u1", team_id="t1", employee_no="E1", display_name="张三",
                         skills=["cashier"], attributes={"门店": "A"}, hourly_cost=22, max_weekly_hours=40))
    session.add(Employee(id="emp_2", user_id="u2", team_id="t1", employee_no="E2", display_name="李四"))
    session.add(Availability(id="av1", employee_id="emp_1", start_date=date(2026, 12, 8),
                             end_date=date(2026, 12, 8), kind="unavailable", status="active"))
    session.add(Availability(id="av2", employee_id="emp_2", start_date=date(2026, 12, 9),
                             end_date=date(2026, 12, 9), kind="preferred", status="active"))
    await session.commit()

    resp = await client.get(
        "/internal/snapshot",
        params={"team_id": "t1", "start": "2026-12-07", "days": 7},
        headers=TOKEN,
    )
    assert resp.status_code == 200
    employees = resp.json()["employees"]
    assert employees[0]["id"] == "emp_1"
    assert employees[0]["unavailable"] == ["2026-12-08"]
    assert employees[1]["preferences"]["wanted_dates"] == ["2026-12-09"]
