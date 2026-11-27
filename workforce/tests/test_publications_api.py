import hashlib
import json

import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy import select

from workforce.auth import Identity, get_identity
from workforce.db import get_session as db_dep
from workforce.main import app
from workforce.models import Assignment, Confirmation, Employee, Notification, Publication

TOKEN = {"X-SSA-Service-Token": "test-token"}


@pytest.fixture
async def client(session, monkeypatch):
    from workforce import internal_api

    monkeypatch.setattr(internal_api.get_workforce_settings(), "service_token", "test-token")

    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    app.dependency_overrides[get_identity] = lambda: Identity("usr_admin", "admin", True)
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


async def _seed(session):
    session.add(Employee(id="emp_1", user_id="u1", team_id="t1", employee_no="E1", display_name="张三"))
    session.add(
        Employee(id="emp_2", user_id=None, team_id="t1", employee_no="E2", display_name="李四")
    )
    await session.commit()


def _body(session_id: str) -> dict:
    solution = {
        "assignments": [
            {"employee_id": "emp_1", "date": "2026-12-07", "shift_id": "morning"},
            {"employee_id": "emp_2", "date": "2026-12-07", "shift_id": "morning"},
        ]
    }
    raw = json.dumps(solution, sort_keys=True).encode()
    return {
        "team_id": "t1",
        "session_id": session_id,
        "period_start": "2026-12-07",
        "days": 7,
        "problem": {"shifts": [{"id": "morning", "start": "08:00", "end": "16:00"}]},
        "solution": solution,
        "result_hash": hashlib.sha256(raw).hexdigest(),
        "published_by": "usr_admin",
    }


async def test_publish_is_idempotent_and_notifies_accounts(client, session):
    await _seed(session)
    first = await client.post("/internal/publications", json=_body("ses_1"), headers=TOKEN)
    assert first.status_code == 201
    second = await client.post("/internal/publications", json=_body("ses_1"), headers=TOKEN)
    assert second.status_code == 200
    assert second.json()["publication_id"] == first.json()["publication_id"]
    assert len((await session.scalars(select(Publication))).all()) == 1
    assert len((await session.scalars(select(Assignment))).all()) == 2
    notifications = (await session.scalars(select(Notification))).all()
    assert len(notifications) == 1
    assert notifications[0].user_id == "u1"


async def test_new_version_supersedes_old_and_inherits_confirmed(client, session):
    await _seed(session)
    first = await client.post("/internal/publications", json=_body("ses_1"), headers=TOKEN)
    first_id = first.json()["publication_id"]
    row = await session.get(
        Confirmation, {"publication_id": first_id, "employee_id": "emp_1"}
    )
    row.status = "confirmed"
    await session.commit()

    body = _body("ses_2")
    body["result_hash"] = "other-hash-123456"
    second = await client.post("/internal/publications", json=body, headers=TOKEN)
    assert second.status_code == 201
    assert second.json()["version"] == 2
    old = await session.get(Publication, first_id)
    assert old.status == "superseded"

    second_id = second.json()["publication_id"]
    inherited = await session.get(
        Confirmation, {"publication_id": second_id, "employee_id": "emp_1"}
    )
    pending = await session.get(
        Confirmation, {"publication_id": second_id, "employee_id": "emp_2"}
    )
    assert inherited.status == "confirmed"
    assert pending.status == "pending"
