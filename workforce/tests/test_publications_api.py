import hashlib
import json
from datetime import UTC, datetime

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
    return _body_for(solution["assignments"], session_id)


def _body_for(assignments: list[dict], session_id: str) -> dict:
    solution = {"assignments": assignments}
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
    row.responded_at = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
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
    original = await session.get(
        Confirmation, {"publication_id": first_id, "employee_id": "emp_1"}
    )
    assert inherited.responded_at is not None
    assert inherited.responded_at.replace(tzinfo=None) == original.responded_at.replace(tzinfo=None)


@pytest.mark.parametrize(
    "override", [{"team_id": "t2"}, {"period_start": "2026-12-14"}]
)
async def test_same_hash_with_different_scope_conflicts(client, session, override):
    await _seed(session)
    assert (await client.post("/internal/publications", json=_body("ses_1"), headers=TOKEN)).status_code == 201
    resp = await client.post("/internal/publications", json={**_body("ses_1"), **override}, headers=TOKEN)
    assert resp.status_code == 409
    assert resp.json()["detail"] == "result_hash_conflict"


async def test_repeat_of_superseded_hash_conflicts(client, session):
    await _seed(session)
    assert (await client.post("/internal/publications", json=_body("ses_1"), headers=TOKEN)).status_code == 201
    newer = _body("ses_2")
    newer["result_hash"] = "other-hash-123456"
    assert (await client.post("/internal/publications", json=newer, headers=TOKEN)).status_code == 201

    resp = await client.post("/internal/publications", json=_body("ses_1"), headers=TOKEN)
    assert resp.status_code == 409
    assert resp.json()["detail"] == "publication_superseded"


async def test_changed_assignment_resets_only_affected_employee(client, session):
    await _seed(session)
    emp_2_account = await session.get(Employee, "emp_2")
    emp_2_account.user_id = "u2"
    await session.commit()
    first = await client.post("/internal/publications", json=_body("ses_1"), headers=TOKEN)
    assert first.status_code == 201
    first_id = first.json()["publication_id"]
    confirmed = await session.get(
        Confirmation, {"publication_id": first_id, "employee_id": "emp_1"}
    )
    confirmed.status = "confirmed"
    await session.commit()

    assignments = [
        {"employee_id": "emp_1", "date": "2026-12-07", "shift_id": "morning"},
        {"employee_id": "emp_2", "date": "2026-12-07", "shift_id": "morning"},
        {"employee_id": "emp_2", "date": "2026-12-08", "shift_id": "morning"},
    ]
    second = await client.post(
        "/internal/publications", json=_body_for(assignments, "ses_2"), headers=TOKEN
    )
    assert second.status_code == 201
    second_id = second.json()["publication_id"]
    emp_1 = await session.get(
        Confirmation, {"publication_id": second_id, "employee_id": "emp_1"}
    )
    emp_2 = await session.get(
        Confirmation, {"publication_id": second_id, "employee_id": "emp_2"}
    )
    assert emp_1.status == "confirmed"
    assert emp_2.status == "pending"

    notifications = (await session.scalars(select(Notification))).all()
    assert [row.user_id for row in notifications if row.user_id == "u1"] == ["u1"]
    assert len([row.user_id for row in notifications if row.user_id == "u2"]) == 2


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(
            lambda body: body["solution"]["assignments"][0].update({"shift_id": "night"}),
            id="unknown-shift",
        ),
        pytest.param(
            lambda body: body["solution"]["assignments"][0].update({"date": "2026-13-01"}),
            id="invalid-date",
        ),
        pytest.param(
            lambda body: body["solution"]["assignments"].append(
                dict(body["solution"]["assignments"][0])
            ),
            id="duplicate-assignment",
        ),
    ],
)
async def test_invalid_assignment_payload_is_rejected(client, session, mutate):
    await _seed(session)
    body = _body("ses_1")
    mutate(body)
    raw = json.dumps(body["solution"], sort_keys=True).encode()
    body["result_hash"] = hashlib.sha256(raw).hexdigest()
    resp = await client.post("/internal/publications", json=body, headers=TOKEN)
    assert resp.status_code == 422
    assert resp.json()["code"] == "validation_error"
    assert (await session.scalars(select(Publication))).all() == []
    assert (await session.scalars(select(Assignment))).all() == []


async def test_assignment_from_other_team_is_rejected(client, session):
    await _seed(session)
    session.add(Employee(id="emp_9", user_id="u9", team_id="t2", employee_no="E9", display_name="王五"))
    await session.commit()
    assignments = [
        {"employee_id": "emp_1", "date": "2026-12-07", "shift_id": "morning"},
        {"employee_id": "emp_9", "date": "2026-12-07", "shift_id": "morning"},
    ]
    body = _body_for(assignments, "ses_1")
    resp = await client.post("/internal/publications", json=body, headers=TOKEN)
    assert resp.status_code == 422
    assert resp.json()["code"] == "validation_error"
    assert "employee_not_in_team" in resp.text
    assert (await session.scalars(select(Publication))).all() == []
    assert (await session.scalars(select(Notification))).all() == []
