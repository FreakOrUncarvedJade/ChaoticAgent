import hashlib
import json
from datetime import UTC, date, datetime

import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from workforce.auth import Identity, get_identity
from workforce.db import get_session as db_dep
from workforce.main import app
from workforce.models import (
    Assignment,
    AuditLog,
    Confirmation,
    Employee,
    Notification,
    Publication,
    TeamManager,
)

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


@pytest.fixture
def as_identity():
    def _apply(identity: Identity) -> None:
        app.dependency_overrides[get_identity] = lambda: identity

    return _apply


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
    audits = (await session.scalars(select(AuditLog))).all()
    assert [(row.action, row.entity_id) for row in audits] == [
        ("publication.publish", first.json()["publication_id"])
    ]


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


async def test_publish_rejects_empty_assignment_list(client, session):
    await _seed(session)
    body = _body_for([], "ses_1")
    resp = await client.post("/internal/publications", json=body, headers=TOKEN)
    assert resp.status_code == 422
    assert resp.json()["code"] == "validation_error"
    assert "empty_schedule" in resp.text
    assert (await session.scalars(select(Publication))).all() == []


@pytest.mark.parametrize(
    "times",
    [("25:00", "09:00"), ("08:00", "08:75"), ("8点", "17:00")],
    ids=["hour-out-of-range", "minute-out-of-range", "not-hhmm"],
)
async def test_publish_rejects_invalid_shift_times(client, session, times):
    await _seed(session)
    body = _body("ses_1")
    body["problem"]["shifts"][0]["start"], body["problem"]["shifts"][0]["end"] = times
    resp = await client.post("/internal/publications", json=body, headers=TOKEN)
    assert resp.status_code == 422
    assert resp.json()["code"] == "validation_error"
    assert "invalid_time" in resp.text
    assert (await session.scalars(select(Publication))).all() == []


@pytest.mark.parametrize(
    ("existing_status", "expected_status"),
    [(None, 409), ("published", 200), ("superseded", 409)],
    ids=["no-winner", "winner-published", "winner-superseded"],
)
async def test_publish_integrity_error_never_500(
    client, session, monkeypatch, existing_status, expected_status
):
    await _seed(session)
    body = _body("ses_1")
    if existing_status is not None:
        session.add(
            Publication(
                id="pub_race",
                team_id="t1",
                session_id="ses_1",
                version=1,
                period_start=date(2026, 12, 7),
                days=7,
                payload={},
                result_hash=body["result_hash"],
                status=existing_status,
            )
        )
        await session.commit()

    from workforce import publications_api

    real_lookup = publications_api._find_publication_by_hash
    lookups = {"count": 0}

    async def miss_then_delegate(session_arg, result_hash):
        lookups["count"] += 1
        if lookups["count"] == 1:
            # 模拟竞态：提交前查询未看到另一事务刚写入的同一 hash。
            return None
        return await real_lookup(session_arg, result_hash)

    monkeypatch.setattr(publications_api, "_find_publication_by_hash", miss_then_delegate)

    real_flush = session.flush
    state = {"raised": False}

    async def conflicting_flush():
        if not state["raised"] and any(isinstance(obj, Publication) for obj in session.new):
            state["raised"] = True
            raise IntegrityError(
                "INSERT INTO publications", {}, Exception("UNIQUE constraint failed")
            )
        await real_flush()

    monkeypatch.setattr(session, "flush", conflicting_flush)

    resp = await client.post("/internal/publications", json=body, headers=TOKEN)
    assert resp.status_code == expected_status
    if existing_status == "published":
        assert resp.json()["publication_id"] == "pub_race"
        assert resp.json()["version"] == 1
    elif existing_status == "superseded":
        assert resp.json()["detail"] == "publication_superseded"
    else:
        assert "publication_conflict" in resp.text


async def _seed_publications(session):
    session.add(
        Publication(id="pub_t1", team_id="t1", session_id="s1", version=1,
                    period_start=date(2026, 12, 7), days=7, payload={}, result_hash="hash_t1")
    )
    session.add(
        Publication(id="pub_t2", team_id="t2", session_id="s2", version=1,
                    period_start=date(2026, 12, 7), days=7, payload={}, result_hash="hash_t2")
    )
    session.add(TeamManager(team_id="t1", user_id="mgr_1"))
    await session.commit()


async def test_team_manager_lists_own_publications(client, session, as_identity):
    await _seed_publications(session)
    as_identity(Identity("mgr_1", "mgr_1", False))
    resp = await client.get("/workforce/api/publications", params={"team_id": "t1"})
    assert resp.status_code == 200
    assert [item["id"] for item in resp.json()["items"]] == ["pub_t1"]


@pytest.mark.parametrize(
    "identity",
    [Identity("mgr_2", "mgr_2", False), Identity("emp_1", "E1", False)],
    ids=["other-team-manager", "employee-outsider"],
)
async def test_outsider_cannot_list_publications(client, session, as_identity, identity):
    await _seed_publications(session)
    as_identity(identity)
    resp = await client.get("/workforce/api/publications", params={"team_id": "t1"})
    assert resp.status_code == 404


async def test_admin_lists_any_team_publications(client, session):
    await _seed_publications(session)
    resp = await client.get("/workforce/api/publications", params={"team_id": "t2"})
    assert resp.status_code == 200
    assert [item["id"] for item in resp.json()["items"]] == ["pub_t2"]


async def test_publication_detail_lists_assignments_and_confirmations(
    client, session, as_identity
):
    await _seed(session)
    created = await client.post("/internal/publications", json=_body("ses_1"), headers=TOKEN)
    publication_id = created.json()["publication_id"]
    session.add(TeamManager(team_id="t1", user_id="mgr_1"))
    await session.commit()
    as_identity(Identity("mgr_1", "mgr_1", False))

    resp = await client.get(f"/workforce/api/publications/{publication_id}")
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["assignments"]) == 2
    assert {item["employee_name"] for item in body["assignments"]} == {"张三", "李四"}
    assert {item["status"] for item in body["confirmations"]} == {"pending"}


async def test_publication_detail_hides_other_teams(client, session, as_identity):
    await _seed(session)
    created = await client.post("/internal/publications", json=_body("ses_1"), headers=TOKEN)
    publication_id = created.json()["publication_id"]
    as_identity(Identity("emp_1", "E1", False))
    resp = await client.get(f"/workforce/api/publications/{publication_id}")
    assert resp.status_code == 404

    as_identity(Identity("usr_admin", "admin", True))
    assert (await client.get("/workforce/api/publications/pub_missing")).status_code == 404


async def test_new_version_resets_removed_employee_and_notifies(client, session):
    await _seed(session)
    removed = await session.get(Employee, "emp_2")
    removed.user_id = "u2"
    await session.commit()
    first = await client.post("/internal/publications", json=_body("ses_1"), headers=TOKEN)
    assert first.status_code == 201

    remaining = [{"employee_id": "emp_1", "date": "2026-12-07", "shift_id": "morning"}]
    second = await client.post(
        "/internal/publications", json=_body_for(remaining, "ses_2"), headers=TOKEN
    )
    assert second.status_code == 201
    second_id = second.json()["publication_id"]

    removed_confirmation = await session.get(
        Confirmation, {"publication_id": second_id, "employee_id": "emp_2"}
    )
    assert removed_confirmation.status == "pending"
    notes = (
        await session.scalars(select(Notification).where(Notification.user_id == "u2"))
    ).all()
    assert "班表已更新" in [row.title for row in notes]
