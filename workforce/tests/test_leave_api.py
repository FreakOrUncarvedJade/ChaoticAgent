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


def _payload() -> dict:
    return {
        "problem": {
            "shifts": [{"id": "morning", "start": "09:00", "end": "17:00", "demand": 1}],
            "constraints": [],
        },
        "solution": {"assignments": []},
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
            payload=_payload(),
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
