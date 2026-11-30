import copy

import httpx
import pytest
from httpx import ASGITransport

from common.db import get_session as db_dep
from common.ids import new_id
from common.models import ScheduleSession, ScheduleTemplate, User
from common.security import hash_password
from orchestrator import auth
from orchestrator.service import app

PASSWORD = "secret-pass"


@pytest.fixture
async def client(session):
    user = User(id=new_id("usr_"), username="admin", password_hash=hash_password(PASSWORD))
    session.add(user)
    await session.commit()

    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    auth.reset_login_rate_limit()
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        assert (
            await c.post("/v1/auth/login", json={"username": "admin", "password": PASSWORD})
        ).status_code == 204
        yield c
    app.dependency_overrides.clear()
    auth.reset_login_rate_limit()


async def _builtin_payload(client: httpx.AsyncClient, name: str = "call_center") -> dict:
    resp = await client.get(f"/v1/templates/{name}")
    assert resp.status_code == 200
    return resp.json()["payload"]


async def test_templates_require_auth(session):
    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        assert (await c.get("/v1/templates")).status_code == 401
    app.dependency_overrides.clear()


async def test_list_includes_builtins_as_read_only(client):
    body = (await client.get("/v1/templates")).json()
    builtins = {item["id"]: item for item in body["items"] if item["source"] == "builtin"}
    assert set(builtins) == {"call_center", "hospital", "chain_store"}
    for item in builtins.values():
        assert item["read_only"] is True
        assert item["stats"]["shifts"] > 0
        assert item["stats"]["employees"] > 0
    assert builtins["call_center"]["stats"]["special"] == 3


async def test_builtin_detail_returns_payload(client):
    body = (await client.get("/v1/templates/hospital")).json()
    assert body["source"] == "builtin"
    assert body["read_only"] is True
    assert body["payload"]["template"] == "hospital"
    assert body["payload"]["shifts"]
    assert body["payload"]["employees"]
    assert body["payload"]["constraints"]


async def test_create_rejects_bad_name_and_payload(client):
    payload = await _builtin_payload(client)
    assert (
        await client.post("/v1/templates", json={"name": "   ", "payload": payload})
    ).status_code == 422
    reserved = await client.post("/v1/templates", json={"name": "call_center", "payload": payload})
    assert reserved.status_code == 409
    assert reserved.json()["code"] == "conflict"

    broken = {**payload, "shifts": [{**payload["shifts"][0], "start": "08:15"}]}
    resp = await client.post("/v1/templates", json={"name": "A", "payload": broken})
    assert resp.status_code == 422
    assert resp.json()["code"] == "validation_error"

    duplicated = copy.deepcopy(payload)
    duplicated["shifts"] = [duplicated["shifts"][0], copy.deepcopy(duplicated["shifts"][0])]
    resp = await client.post("/v1/templates", json={"name": "A", "payload": duplicated})
    assert resp.status_code == 422


async def test_create_roundtrip_forces_template_name_and_delete(client):
    payload = await _builtin_payload(client)
    payload["template"] = "something-else"
    payload["shifts"][0]["requirements"] = {"store": "A"}
    payload["employees"][0]["attributes"] = {"store": "A"}
    created = await client.post("/v1/templates", json={"name": "A", "payload": payload})
    assert created.status_code == 201
    body = created.json()
    assert body["id"].startswith("tpl_")
    assert body["name"] == "A"
    assert body["payload"]["template"] == "A"
    assert body["payload"]["shifts"][0]["requirements"] == {"store": "A"}
    assert body["payload"]["employees"][0]["attributes"] == {"store": "A"}

    detail = await client.get(f"/v1/templates/{body['id']}")
    assert detail.status_code == 200
    assert detail.json()["payload"]["template"] == "A"

    assert (await client.delete(f"/v1/templates/{body['id']}")).status_code == 204
    assert (await client.get(f"/v1/templates/{body['id']}")).status_code == 404


async def test_duplicate_name_is_conflict_case_insensitively(client):
    payload = await _builtin_payload(client)
    assert (await client.post("/v1/templates", json={"name": "A", "payload": payload})).status_code == 201
    dup = await client.post("/v1/templates", json={"name": "a", "payload": payload})
    assert dup.status_code == 409
    assert dup.json()["code"] == "conflict"


async def test_update_and_rename_conflict(client):
    payload = await _builtin_payload(client)
    first = (await client.post("/v1/templates", json={"name": "A", "payload": payload})).json()
    second = (await client.post("/v1/templates", json={"name": "B", "payload": payload})).json()

    renamed = await client.put(f"/v1/templates/{second['id']}", json={"name": "A"})
    assert renamed.status_code == 409

    updated = await client.put(
        f"/v1/templates/{first['id']}",
        json={"name": "A2", "payload": {**payload, "template": "ignored"}},
    )
    assert updated.status_code == 200
    assert updated.json()["name"] == "A2"
    assert updated.json()["payload"]["template"] == "A2"


async def test_builtin_templates_cannot_be_modified_or_deleted(client):
    payload = await _builtin_payload(client)
    assert (await client.put("/v1/templates/call_center", json={"payload": payload})).status_code == 409
    assert (await client.delete("/v1/templates/call_center")).status_code == 409


async def test_validate_reports_ok_and_capacity_error(client):
    payload = await _builtin_payload(client)
    ok = await client.post("/v1/templates/validate", json={"payload": payload})
    assert ok.status_code == 200
    assert ok.json()["ok"] is True

    overloaded = copy.deepcopy(payload)
    overloaded["shifts"] = [
        {"id": "long", "start": "08:00", "end": "18:00", "demand": 20, "required_skills": ["L1"]}
    ]
    overloaded["employees"] = [{"id": "E1", "skills": ["L1"], "max_weekly_hours": 8}]
    resp = await client.post("/v1/templates/validate", json={"payload": overloaded})
    assert resp.status_code == 200
    assert resp.json()["ok"] is False
    assert resp.json()["issues"]


async def test_list_tolerates_invalid_stored_payload(client, session):
    session.add(ScheduleTemplate(id="tpl_bad", name="broken", payload={"nope": True}))
    await session.commit()

    resp = await client.get("/v1/templates")
    assert resp.status_code == 200
    row = next(item for item in resp.json()["items"] if item["id"] == "tpl_bad")
    assert row["invalid"] is True
    assert row["stats"] is None


async def test_start_session_from_custom_template(client, session):
    payload = await _builtin_payload(client)
    created = (
        await client.post("/v1/templates", json={"name": "A", "payload": payload})
    ).json()

    resp = await client.post(
        "/v1/sessions", json={"requirement_text": "夜班尽量平均", "template_id": created["id"]}
    )
    assert resp.status_code == 202
    record = await session.get(ScheduleSession, resp.json()["session_id"])
    assert record is not None
    assert record.base_problem["template"] == "A"

    detail = await client.get(f"/v1/sessions/{record.id}")
    assert detail.status_code == 200


async def test_start_session_rejects_ambiguous_template_sources(client):
    payload = await _builtin_payload(client)
    created = (
        await client.post("/v1/templates", json={"name": "A", "payload": payload})
    ).json()

    both = await client.post(
        "/v1/sessions",
        json={"requirement_text": "x", "template_id": created["id"], "scenario_id": "scn_x"},
    )
    assert both.status_code == 422

    explicit = await client.post(
        "/v1/sessions",
        json={"requirement_text": "x", "template_id": created["id"], "template": "call_center"},
    )
    assert explicit.status_code == 422

    missing = await client.post(
        "/v1/sessions", json={"requirement_text": "x", "template_id": "tpl_missing"}
    )
    assert missing.status_code == 404


async def test_employee_can_read_but_not_write_templates(session):
    session.add(User(id=new_id("usr_"), username="admin", password_hash=hash_password(PASSWORD)))
    session.add(User(id=new_id("usr_"), username="E1001", password_hash=hash_password(PASSWORD)))
    await session.commit()

    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    auth.reset_login_rate_limit()
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        login = await c.post("/v1/auth/login", json={"username": "E1001", "password": PASSWORD})
        assert login.status_code == 204
        payload = (await c.get("/v1/templates/call_center")).json()["payload"]
        assert (await c.get("/v1/templates")).status_code == 200
        assert (
            await c.post("/v1/templates", json={"name": "X", "payload": payload})
        ).status_code == 403
        assert (
            await c.put("/v1/templates/tpl_missing", json={"name": "X"})
        ).status_code == 403
        assert (await c.delete("/v1/templates/tpl_missing")).status_code == 403
    app.dependency_overrides.clear()
    auth.reset_login_rate_limit()

