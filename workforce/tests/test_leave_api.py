from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy import select

from workforce.auth import Identity, get_identity
from workforce.db import get_session as db_dep
from workforce.main import app
from workforce.models import (
    Assignment,
    AuditLog,
    Availability,
    Confirmation,
    Employee,
    LeaveRequest,
    Notification,
    Publication,
    Team,
    TeamManager,
)

TEAM_TZ = "Asia/Shanghai"


def _today() -> date:
    return datetime.now(ZoneInfo(TEAM_TZ)).date()


def _payload(start: date) -> dict:
    return {
        "problem": {
            "shifts": [{"id": "morning", "start": "09:00", "end": "17:00", "demand": 1}],
            "constraints": [],
        },
        "solution": {
            "assignments": [
                {
                    "employee_id": "e1",
                    "date": (start + timedelta(days=1)).isoformat(),
                    "shift_id": "morning",
                    "start_time": "09:00",
                    "end_time": "17:00",
                },
                {
                    "employee_id": "e2",
                    "date": (start + timedelta(days=1)).isoformat(),
                    "shift_id": "morning",
                    "start_time": "09:00",
                    "end_time": "17:00",
                },
            ]
        },
    }


@pytest.fixture
async def client(session):
    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    app.dependency_overrides[get_identity] = lambda: Identity("usr_admin", "admin", True)
    async with httpx.AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        yield c
    app.dependency_overrides.clear()


@pytest.fixture
def as_identity():
    def _apply(identity: Identity) -> None:
        app.dependency_overrides[get_identity] = lambda: identity

    return _apply


async def _seed(session) -> None:
    session.add(Team(id="t1", name="A店", timezone=TEAM_TZ))
    session.add(Team(id="t2", name="B店", timezone=TEAM_TZ))
    session.add(TeamManager(team_id="t1", user_id="u_mgr"))
    session.add(
        Employee(id="e1", user_id="u1", team_id="t1", employee_no="E1", display_name="张三")
    )
    session.add(
        Employee(id="e2", user_id="u2", team_id="t1", employee_no="E2", display_name="李四")
    )
    start = _today() + timedelta(days=7)
    session.add(
        Publication(
            id="pub1",
            team_id="t1",
            session_id="s1",
            version=2,
            period_start=start,
            days=7,
            status="published",
            payload=_payload(start),
            result_hash="h1",
        )
    )
    session.add(
        Assignment(
            id="a1",
            publication_id="pub1",
            employee_id="e1",
            date=start + timedelta(days=1),
            shift_id="morning",
            start_time="09:00",
            end_time="17:00",
        )
    )
    session.add(
        Assignment(
            id="a2",
            publication_id="pub1",
            employee_id="e2",
            date=start + timedelta(days=1),
            shift_id="morning",
            start_time="09:00",
            end_time="17:00",
        )
    )
    session.add(Confirmation(publication_id="pub1", employee_id="e1", status="confirmed"))
    session.add(Confirmation(publication_id="pub1", employee_id="e2", status="confirmed"))
    await session.commit()


def _leave_body(offset: int = 8, days: int = 1, reason: str = "家中有事") -> dict:
    start = _today() + timedelta(days=offset)
    return {
        "start_date": start.isoformat(),
        "end_date": (start + timedelta(days=days - 1)).isoformat(),
        "reason": reason,
    }


async def test_submit_creates_pending_with_impact(client, session, as_identity):
    await _seed(session)
    as_identity(Identity("u1", "E1", False))

    resp = await client.post("/workforce/api/me/leave-requests", json=_leave_body())

    assert resp.status_code == 201
    body = resp.json()
    assert body["status"] == "pending"
    assert body["employee_id"] == "e1"
    assert body["impact"]["assignment_count"] == 1
    assert body["impact"]["publications"][0]["version"] == 2
    assert body["impact"]["publications"][0]["assignments"][0]["shift_id"] == "morning"

    notes = (
        await session.scalars(select(Notification).where(Notification.type == "leave"))
    ).all()
    assert [note.user_id for note in notes] == ["u_mgr"]
    audits = (await session.scalars(select(AuditLog))).all()
    assert [(row.action, row.entity_id) for row in audits] == [
        ("leave.submit", body["id"])
    ]


async def test_submit_without_employee_record_is_404(client, session, as_identity):
    await _seed(session)
    as_identity(Identity("u9", "ghost", False))
    resp = await client.post("/workforce/api/me/leave-requests", json=_leave_body())
    assert resp.status_code == 404


async def test_submit_short_reason_is_422(client, session, as_identity):
    await _seed(session)
    as_identity(Identity("u1", "E1", False))
    resp = await client.post("/workforce/api/me/leave-requests", json=_leave_body(reason="家"))
    assert resp.status_code == 422
    assert resp.json()["detail"] == "leave_reason_required"


async def test_submit_reversed_dates_is_422(client, session, as_identity):
    await _seed(session)
    as_identity(Identity("u1", "E1", False))
    start = _today() + timedelta(days=8)
    resp = await client.post(
        "/workforce/api/me/leave-requests",
        json={
            "start_date": (start + timedelta(days=1)).isoformat(),
            "end_date": start.isoformat(),
            "reason": "家中有事",
        },
    )
    assert resp.status_code == 422
    assert resp.json()["detail"] == "invalid_date_range"


async def test_submit_past_date_is_422(client, session, as_identity):
    await _seed(session)
    as_identity(Identity("u1", "E1", False))
    resp = await client.post(
        "/workforce/api/me/leave-requests", json=_leave_body(offset=-1)
    )
    assert resp.status_code == 422
    assert resp.json()["detail"] == "leave_in_past"


async def test_submit_overlapping_pending_or_approved_is_409(client, session, as_identity):
    await _seed(session)
    start = _today() + timedelta(days=8)
    session.add(
        LeaveRequest(
            id="lv1",
            employee_id="e1",
            team_id="t1",
            start_date=start,
            end_date=start + timedelta(days=1),
            reason="已有申请",
            status="pending",
        )
    )
    await session.commit()
    as_identity(Identity("u1", "E1", False))

    resp = await client.post("/workforce/api/me/leave-requests", json=_leave_body())

    assert resp.status_code == 409
    assert resp.json()["detail"] == "leave_overlap"


async def test_submit_overlapping_approved_is_409(client, session, as_identity):
    await _seed(session)
    start = _today() + timedelta(days=8)
    session.add(
        LeaveRequest(
            id="lv1",
            employee_id="e1",
            team_id="t1",
            start_date=start,
            end_date=start,
            reason="已批准",
            status="approved",
        )
    )
    await session.commit()
    as_identity(Identity("u1", "E1", False))

    resp = await client.post("/workforce/api/me/leave-requests", json=_leave_body())
    assert resp.status_code == 409


async def test_my_requests_only_mine_and_newest_first(client, session, as_identity):
    await _seed(session)
    start = _today() + timedelta(days=8)
    session.add(
        LeaveRequest(
            id="lv_old",
            employee_id="e1",
            team_id="t1",
            start_date=start,
            end_date=start,
            reason="旧申请",
            status="rejected",
            created_at=datetime(2026, 11, 1, tzinfo=UTC),
        )
    )
    session.add(
        LeaveRequest(
            id="lv_new",
            employee_id="e1",
            team_id="t1",
            start_date=start + timedelta(days=3),
            end_date=start + timedelta(days=3),
            reason="新申请",
            status="pending",
            created_at=datetime(2026, 11, 2, tzinfo=UTC),
        )
    )
    session.add(
        LeaveRequest(
            id="lv_other",
            employee_id="e2",
            team_id="t1",
            start_date=start,
            end_date=start,
            reason="别人的",
            status="pending",
        )
    )
    await session.commit()
    as_identity(Identity("u1", "E1", False))

    body = (await client.get("/workforce/api/me/leave-requests")).json()

    assert [item["id"] for item in body["items"]] == ["lv_new", "lv_old"]


async def test_manager_list_is_team_scoped_with_impact(client, session, as_identity):
    await _seed(session)
    start = _today() + timedelta(days=8)
    session.add(
        LeaveRequest(
            id="lv_pending",
            employee_id="e1",
            team_id="t1",
            start_date=start,
            end_date=start,
            reason="待审批",
            status="pending",
            created_at=datetime(2026, 11, 2, tzinfo=UTC),
        )
    )
    session.add(
        LeaveRequest(
            id="lv_done",
            employee_id="e2",
            team_id="t1",
            start_date=start + timedelta(days=3),
            end_date=start + timedelta(days=3),
            reason="已处理",
            status="approved",
            created_at=datetime(2026, 11, 1, tzinfo=UTC),
        )
    )
    await session.commit()
    as_identity(Identity("u_mgr", "mgr", False))

    body = (await client.get("/workforce/api/leave-requests?team_id=t1")).json()

    assert [item["id"] for item in body["items"]] == ["lv_pending", "lv_done"]
    pending = body["items"][0]
    assert pending["employee_name"] == "张三"
    assert pending["impact"]["assignment_count"] == 1

    other = await client.get("/workforce/api/leave-requests?team_id=t2")
    assert other.status_code == 404

    as_identity(Identity("u1", "E1", False))
    denied = await client.get("/workforce/api/leave-requests?team_id=t1")
    assert denied.status_code == 404


async def test_summary_counts_pending_leaves(client, session):
    await _seed(session)
    start = _today() + timedelta(days=8)
    session.add(
        LeaveRequest(
            id="lv1",
            employee_id="e1",
            team_id="t1",
            start_date=start,
            end_date=start,
            reason="待审批",
            status="pending",
        )
    )
    await session.commit()

    body = (await client.get("/workforce/api/operations/summary")).json()
    t1 = next(item for item in body["items"] if item["team_id"] == "t1")
    assert t1["pending_leaves"] == 1
    t2 = next(item for item in body["items"] if item["team_id"] == "t2")
    assert t2["pending_leaves"] == 0


async def _submitted(client, as_identity, offset: int = 8, days: int = 1) -> dict:
    as_identity(Identity("u1", "E1", False))
    resp = await client.post(
        "/workforce/api/me/leave-requests", json=_leave_body(offset=offset, days=days)
    )
    assert resp.status_code == 201
    return resp.json()


async def _approve(client, as_identity, request_id: str, note: str = ""):
    as_identity(Identity("u_mgr", "mgr", False))
    return await client.post(
        f"/workforce/api/leave-requests/{request_id}/decision",
        json={"action": "approve", "note": note},
    )


async def test_approve_without_impact_only_writes_availability(
    client, session, as_identity
):
    await _seed(session)
    submitted = await _submitted(client, as_identity, offset=10)

    resp = await _approve(client, as_identity, submitted["id"])

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "approved"
    assert body["revisions"] == []
    availability = await session.get(Availability, body["availability_id"])
    assert availability is not None
    assert availability.kind == "unavailable"
    assert availability.start_date == _today() + timedelta(days=10)
    publications = (await session.scalars(select(Publication))).all()
    assert len(publications) == 1
    assert publications[0].status == "published"

    notes = (
        await session.scalars(
            select(Notification).where(Notification.title == "请假已批准")
        )
    ).all()
    assert [note.user_id for note in notes] == ["u1"]
    audits = (await session.scalars(select(AuditLog))).all()
    assert [row.action for row in audits] == ["leave.submit", "leave.approve"]


async def test_approve_with_impact_creates_new_version(client, session, as_identity):
    await _seed(session)
    submitted = await _submitted(client, as_identity, offset=8)

    resp = await _approve(client, as_identity, submitted["id"])

    assert resp.status_code == 200
    body = resp.json()
    assert len(body["revisions"]) == 1
    revision = body["revisions"][0]
    assert revision["version"] == 3
    assert revision["removed_assignments"] == 1

    old = await session.get(Publication, "pub1")
    assert old.status == "superseded"
    new = await session.get(Publication, revision["publication_id"])
    assert new.status == "published"
    assert new.version == 3
    assert new.period_start == old.period_start
    assert new.published_by == "u_mgr"

    remaining = (
        await session.scalars(
            select(Assignment).where(Assignment.publication_id == new.id)
        )
    ).all()
    assert [row.employee_id for row in remaining] == ["e2"]
    payload_assignments = new.payload["solution"]["assignments"]
    assert [item["employee_id"] for item in payload_assignments] == ["e2"]

    confirmations = {
        row.employee_id: row.status
        for row in (
            await session.scalars(
                select(Confirmation).where(Confirmation.publication_id == new.id)
            )
        ).all()
    }
    assert "e1" not in confirmations
    assert confirmations["e2"] == "confirmed"

    titles = (await session.scalars(select(Notification.title))).all()
    assert titles.count("班表已更新") == 0
    assert titles.count("请假已批准") == 1
    assert titles.count("新的请假申请") == 1

    audit_actions = (await session.scalars(select(AuditLog.action))).all()
    assert audit_actions == [
        "leave.submit",
        "publication.leave_revision",
        "leave.approve",
    ]

    as_identity(Identity("u1", "E1", False))
    schedule = (await client.get("/workforce/api/me/schedule")).json()
    assert schedule["publication"]["version"] == 3
    assert schedule["assignments"] == []


async def test_approve_twice_is_409(client, session, as_identity):
    await _seed(session)
    submitted = await _submitted(client, as_identity, offset=10)
    await _approve(client, as_identity, submitted["id"])

    again = await _approve(client, as_identity, submitted["id"])

    assert again.status_code == 409
    assert again.json()["detail"] == "leave_already_decided"


async def test_approve_expired_request_is_409(client, session, as_identity):
    await _seed(session)
    session.add(
        LeaveRequest(
            id="lv_expired",
            employee_id="e1",
            team_id="t1",
            start_date=_today() - timedelta(days=2),
            end_date=_today() - timedelta(days=1),
            reason="过期申请",
            status="pending",
        )
    )
    await session.commit()

    resp = await _approve(client, as_identity, "lv_expired")

    assert resp.status_code == 409
    assert resp.json()["detail"] == "leave_expired"


async def test_reject_requires_note_and_keeps_schedule(client, session, as_identity):
    await _seed(session)
    submitted = await _submitted(client, as_identity, offset=8)

    as_identity(Identity("u_mgr", "mgr", False))
    missing = await client.post(
        f"/workforce/api/leave-requests/{submitted['id']}/decision",
        json={"action": "reject", "note": ""},
    )
    assert missing.status_code == 422
    assert missing.json()["detail"] == "decision_note_required"

    resp = await client.post(
        f"/workforce/api/leave-requests/{submitted['id']}/decision",
        json={"action": "reject", "note": "人手不足"},
    )

    assert resp.status_code == 200
    assert resp.json()["status"] == "rejected"
    assert (await session.get(Publication, "pub1")).status == "published"
    assert (await session.scalars(select(Availability))).all() == []
    notes = (
        await session.scalars(
            select(Notification).where(Notification.title == "请假未通过")
        )
    ).all()
    assert [note.user_id for note in notes] == ["u1"]
    audits = (await session.scalars(select(AuditLog.action))).all()
    assert audits == ["leave.submit", "leave.reject"]


async def test_cross_team_decision_is_404(client, session, as_identity):
    await _seed(session)
    session.add(
        Employee(id="e3", user_id="u3", team_id="t2", employee_no="E3", display_name="王五")
    )
    session.add(
        LeaveRequest(
            id="lv_t2",
            employee_id="e3",
            team_id="t2",
            start_date=_today() + timedelta(days=8),
            end_date=_today() + timedelta(days=8),
            reason="别队申请",
            status="pending",
        )
    )
    await session.commit()

    resp = await _approve(client, as_identity, "lv_t2")

    assert resp.status_code == 404
    assert (await session.get(LeaveRequest, "lv_t2")).status == "pending"


async def test_approved_leave_appears_in_snapshot(client, session, as_identity, monkeypatch):
    from workforce import internal_api

    monkeypatch.setattr(internal_api.get_workforce_settings(), "service_token", "test-token")
    await _seed(session)
    submitted = await _submitted(client, as_identity, offset=10)
    await _approve(client, as_identity, submitted["id"])

    resp = await client.get(
        "/internal/snapshot",
        params={"team_id": "t1", "start": (_today() + timedelta(days=9)).isoformat(), "days": 5},
        headers={"X-SSA-Service-Token": "test-token"},
    )

    assert resp.status_code == 200
    e1 = next(item for item in resp.json()["employees"] if item["id"] == "e1")
    assert (_today() + timedelta(days=10)).isoformat() in e1["unavailable"]


async def test_leave_spanning_two_periods_revises_both(client, session, as_identity):
    await _seed(session)
    second_start = _today() + timedelta(days=14)
    session.add(
        Publication(
            id="pub2",
            team_id="t1",
            session_id="s2",
            version=1,
            period_start=second_start,
            days=7,
            status="published",
            payload={
                "problem": {
                    "shifts": [{"id": "morning", "start": "09:00", "end": "17:00", "demand": 1}],
                    "constraints": [],
                },
                "solution": {
                    "assignments": [
                        {
                            "employee_id": "e1",
                            "date": (second_start + timedelta(days=1)).isoformat(),
                            "shift_id": "morning",
                            "start_time": "09:00",
                            "end_time": "17:00",
                        }
                    ]
                },
            },
            result_hash="h2",
        )
    )
    session.add(
        Assignment(
            id="b1",
            publication_id="pub2",
            employee_id="e1",
            date=second_start + timedelta(days=1),
            shift_id="morning",
            start_time="09:00",
            end_time="17:00",
        )
    )
    await session.commit()

    submitted = await _submitted(client, as_identity, offset=8, days=8)

    resp = await _approve(client, as_identity, submitted["id"])

    assert resp.status_code == 200
    revisions = resp.json()["revisions"]
    assert len(revisions) == 2
    assert {item["version"] for item in revisions} == {3, 2}
    assert [item["removed_assignments"] for item in revisions] == [1, 1]
    assert (await session.get(Publication, "pub1")).status == "superseded"
    assert (await session.get(Publication, "pub2")).status == "superseded"
    by_version = {item["version"]: item for item in revisions}
    for version, expected_rows in [(3, ["e2"]), (2, [])]:
        new = await session.get(Publication, by_version[version]["publication_id"])
        assert new.status == "published"
        rows = (
            await session.scalars(
                select(Assignment).where(Assignment.publication_id == new.id)
            )
        ).all()
        assert [row.employee_id for row in rows] == expected_rows
        assert [
            item["employee_id"] for item in new.payload["solution"]["assignments"]
        ] == expected_rows
    audit_actions = (await session.scalars(select(AuditLog.action))).all()
    assert audit_actions.count("publication.leave_revision") == 2


async def test_last_assignment_removed_publishes_empty_version(
    client, session, as_identity
):
    await _seed(session)
    solo_start = _today() + timedelta(days=20)
    session.add(
        Publication(
            id="pub_solo",
            team_id="t1",
            session_id="s3",
            version=1,
            period_start=solo_start,
            days=7,
            status="published",
            payload={
                "problem": {
                    "shifts": [{"id": "morning", "start": "09:00", "end": "17:00", "demand": 1}],
                    "constraints": [],
                },
                "solution": {
                    "assignments": [
                        {
                            "employee_id": "e1",
                            "date": solo_start.isoformat(),
                            "shift_id": "morning",
                            "start_time": "09:00",
                            "end_time": "17:00",
                        }
                    ]
                },
            },
            result_hash="h4",
        )
    )
    session.add(
        Assignment(
            id="solo1",
            publication_id="pub_solo",
            employee_id="e1",
            date=solo_start,
            shift_id="morning",
            start_time="09:00",
            end_time="17:00",
        )
    )
    await session.commit()

    submitted = await _submitted(client, as_identity, offset=20)

    resp = await _approve(client, as_identity, submitted["id"])

    assert resp.status_code == 200
    revision = resp.json()["revisions"][0]
    new = await session.get(Publication, revision["publication_id"])
    assert new.status == "published"
    assert (
        await session.scalars(
            select(Assignment).where(Assignment.publication_id == new.id)
        )
    ).all() == []
    assert (
        await session.scalars(
            select(Confirmation).where(Confirmation.publication_id == new.id)
        )
    ).all() == []


async def test_approve_overlapping_approved_request_is_409(
    client, session, as_identity
):
    await _seed(session)
    start = _today() + timedelta(days=8)
    session.add(
        LeaveRequest(
            id="lv_approved",
            employee_id="e1",
            team_id="t1",
            start_date=start,
            end_date=start + timedelta(days=1),
            reason="已批准",
            status="approved",
        )
    )
    session.add(
        LeaveRequest(
            id="lv_pending",
            employee_id="e1",
            team_id="t1",
            start_date=start + timedelta(days=1),
            end_date=start + timedelta(days=2),
            reason="重叠申请",
            status="pending",
        )
    )
    await session.commit()

    resp = await _approve(client, as_identity, "lv_pending")

    assert resp.status_code == 409
    assert resp.json()["detail"] == "leave_overlap"
    assert (await session.get(LeaveRequest, "lv_pending")).status == "pending"


async def test_invalid_payload_is_500(client, session, as_identity):
    await _seed(session)
    publication = await session.get(Publication, "pub1")
    publication.payload = {"problem": {}, "solution": {"assignments": "broken"}}
    await session.commit()
    submitted = await _submitted(client, as_identity, offset=8)

    resp = await _approve(client, as_identity, submitted["id"])

    assert resp.status_code == 500
    assert resp.json()["detail"] == "invalid_publication_payload"
    # 审批整体回滚：申请回到待审批，不留下半成品 availability 或通知。
    assert (await session.get(LeaveRequest, submitted["id"])).status == "pending"
    assert (await session.scalars(select(Availability))).all() == []
    assert (await session.scalars(select(Publication))).all() != []


def test_inherits_confirmation_rules():
    from workforce.revisions import inherits_confirmation

    unchanged = [("2026-12-08", "morning")]
    assert inherits_confirmation("confirmed", unchanged, list(unchanged)) is True
    assert inherits_confirmation("confirmed", unchanged, [("2026-12-09", "morning")]) is False
    assert inherits_confirmation("pending", unchanged, list(unchanged)) is False
    assert inherits_confirmation(None, [], []) is False
