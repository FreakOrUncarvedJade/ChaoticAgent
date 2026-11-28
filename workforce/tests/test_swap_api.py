from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from workforce import revisions
from workforce.auth import Identity, get_identity
from workforce.db import get_session as db_dep
from workforce.main import app
from workforce.models import (
    Assignment,
    AuditLog,
    Availability,
    Confirmation,
    Employee,
    Notification,
    Publication,
    SwapRequest,
    Team,
    TeamManager,
)

TEAM_TZ = "Asia/Shanghai"


def _next_monday() -> date:
    today = datetime.now(ZoneInfo(TEAM_TZ)).date()
    return today + timedelta(days=(7 - today.weekday()) % 7 or 7)


PERIOD_START = _next_monday()
DAY0 = PERIOD_START
DAY1 = PERIOD_START + timedelta(days=1)


def _shifts() -> list[dict]:
    return [
        {"id": "morning", "start": "09:00", "end": "17:00", "demand": 2},
        {"id": "evening", "start": "17:00", "end": "21:00", "demand": 1},
        {
            "id": "cashier",
            "start": "09:00",
            "end": "17:00",
            "demand": 1,
            "required_skills": ["收银"],
        },
    ]


def _assignment_row(
    employee_id: str, day: date, shift_id: str, start: str, end: str
) -> dict:
    return {
        "employee_id": employee_id,
        "date": day.isoformat(),
        "shift_id": shift_id,
        "start_time": start,
        "end_time": end,
    }


def _payload() -> dict:
    return {
        "problem": {"shifts": _shifts(), "constraints": []},
        "solution": {
            "assignments": [
                _assignment_row("e1", DAY0, "morning", "09:00", "17:00"),
                _assignment_row("e2", DAY1, "evening", "17:00", "21:00"),
                _assignment_row("e3", DAY0, "morning", "09:00", "17:00"),
                _assignment_row("e5", DAY0, "cashier", "09:00", "17:00"),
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


def _employee(user_id: str) -> Identity:
    return Identity(user_id, user_id, False)


async def _seed(session) -> None:
    session.add(Team(id="t1", name="A店", timezone=TEAM_TZ))
    session.add(Team(id="t2", name="B店", timezone=TEAM_TZ))
    session.add(TeamManager(team_id="t1", user_id="u_mgr"))
    session.add_all(
        [
            Employee(
                id="e1",
                user_id="u1",
                team_id="t1",
                employee_no="E1",
                display_name="张三",
                skills=["收银"],
            ),
            Employee(
                id="e2", user_id="u2", team_id="t1", employee_no="E2", display_name="李四"
            ),
            Employee(
                id="e3", user_id="u3", team_id="t1", employee_no="E3", display_name="王五"
            ),
            Employee(
                id="e4",
                user_id="u4",
                team_id="t1",
                employee_no="E4",
                display_name="赵六",
                active=False,
            ),
            Employee(
                id="e5", user_id="u5", team_id="t1", employee_no="E5", display_name="孙七"
            ),
        ]
    )
    session.add(
        Publication(
            id="pub1",
            team_id="t1",
            session_id="s1",
            version=2,
            period_start=PERIOD_START,
            days=7,
            status="published",
            payload=_payload(),
            result_hash="h1",
        )
    )
    session.add_all(
        [
            Assignment(
                id="a1",
                publication_id="pub1",
                employee_id="e1",
                date=DAY0,
                shift_id="morning",
                start_time="09:00",
                end_time="17:00",
            ),
            Assignment(
                id="a2",
                publication_id="pub1",
                employee_id="e2",
                date=DAY1,
                shift_id="evening",
                start_time="17:00",
                end_time="21:00",
            ),
            Assignment(
                id="a3",
                publication_id="pub1",
                employee_id="e3",
                date=DAY0,
                shift_id="morning",
                start_time="09:00",
                end_time="17:00",
            ),
            Assignment(
                id="a5",
                publication_id="pub1",
                employee_id="e5",
                date=DAY0,
                shift_id="cashier",
                start_time="09:00",
                end_time="17:00",
            ),
        ]
    )
    session.add_all(
        [
            Confirmation(publication_id="pub1", employee_id="e1", status="confirmed"),
            Confirmation(publication_id="pub1", employee_id="e2", status="confirmed"),
            Confirmation(publication_id="pub1", employee_id="e3", status="confirmed"),
        ]
    )
    await session.commit()


def _swap_body(**overrides) -> dict:
    body = {
        "publication_id": "pub1",
        "kind": "swap",
        "target_employee_id": "e2",
        "date": DAY0.isoformat(),
        "shift_id": "morning",
        "target_date": DAY1.isoformat(),
        "target_shift_id": "evening",
        "reason": "那天有事",
    }
    body.update(overrides)
    return body


async def _submit(client, as_identity) -> dict:
    as_identity(_employee("u1"))
    resp = await client.post("/workforce/api/me/swap-requests", json=_swap_body())
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _pending_manager(client, as_identity) -> dict:
    submitted = await _submit(client, as_identity)
    as_identity(_employee("u2"))
    resp = await client.post(
        f"/workforce/api/swap-requests/{submitted['id']}/target-decision",
        json={"action": "accept", "note": "可以"},
    )
    assert resp.status_code == 200, resp.text
    return submitted


def _codes(resp) -> set[str]:
    return {item["code"] for item in resp.json()["detail"]["violations"]}


async def test_teammates_only_active_same_team(client, session, as_identity):
    await _seed(session)
    as_identity(_employee("u1"))

    body = (await client.get("/workforce/api/me/teammates")).json()

    assert body["publication_id"] == "pub1"
    assert [item["employee_id"] for item in body["items"]] == ["e2", "e3", "e5"]
    by_id = {item["employee_id"]: item for item in body["items"]}
    assert by_id["e2"]["assignments"] == [
        {
            "date": DAY1.isoformat(),
            "shift_id": "evening",
            "start_time": "17:00",
            "end_time": "21:00",
        }
    ]
    assert by_id["e3"]["assignments"][0]["shift_id"] == "morning"


async def test_submit_swap_creates_pending_target(client, session, as_identity):
    await _seed(session)
    as_identity(_employee("u1"))

    resp = await client.post("/workforce/api/me/swap-requests", json=_swap_body())

    assert resp.status_code == 201
    body = resp.json()
    assert body["status"] == "pending_target"
    assert body["kind"] == "swap"
    assert body["requester"]["employee_id"] == "e1"
    assert body["target"]["employee_id"] == "e2"
    assert body["validation"] == []

    notes = (
        await session.scalars(select(Notification).where(Notification.type == "swap"))
    ).all()
    assert [(note.user_id, note.title) for note in notes] == [("u2", "收到换班请求")]
    actions = (await session.scalars(select(AuditLog.action))).all()
    assert actions == ["swap.submit"]


async def test_submit_missing_employee_is_404(client, session, as_identity):
    await _seed(session)
    as_identity(_employee("ghost"))

    resp = await client.post("/workforce/api/me/swap-requests", json=_swap_body())

    assert resp.status_code == 404


async def test_submit_skill_mismatch(client, session, as_identity):
    await _seed(session)
    as_identity(_employee("u2"))

    resp = await client.post(
        "/workforce/api/me/swap-requests",
        json=_swap_body(
            target_employee_id="e5",
            date=DAY1.isoformat(),
            shift_id="evening",
            target_date=DAY0.isoformat(),
            target_shift_id="cashier",
        ),
    )

    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "swap_rule_violation"
    assert "skill_mismatch" in _codes(resp)


async def test_submit_same_day_conflict(client, session, as_identity):
    await _seed(session)
    session.add(
        Assignment(
            id="x3",
            publication_id="pub1",
            employee_id="e3",
            date=DAY0,
            shift_id="evening",
            start_time="17:00",
            end_time="21:00",
        )
    )
    await session.commit()
    as_identity(_employee("u1"))

    resp = await client.post(
        "/workforce/api/me/swap-requests",
        json=_swap_body(
            target_employee_id="e3",
            target_date=DAY0.isoformat(),
            target_shift_id="evening",
        ),
    )

    assert resp.status_code == 422
    assert "same_day_conflict" in _codes(resp)


async def test_submit_unavailable(client, session, as_identity):
    await _seed(session)
    session.add(
        Availability(
            id="av1",
            employee_id="e2",
            start_date=DAY0,
            end_date=DAY0,
            kind="unavailable",
            status="active",
        )
    )
    await session.commit()
    as_identity(_employee("u1"))

    resp = await client.post("/workforce/api/me/swap-requests", json=_swap_body())

    assert resp.status_code == 422
    assert "unavailable" in _codes(resp)


async def test_submit_weekly_hours_exceeded(client, session, as_identity):
    await _seed(session)
    employee = await session.get(Employee, "e2")
    employee.max_weekly_hours = 10
    await session.commit()
    as_identity(_employee("u1"))

    resp = await client.post(
        "/workforce/api/me/swap-requests",
        json=_swap_body(kind="giveaway", target_date=None, target_shift_id=None),
    )

    assert resp.status_code == 422
    assert "weekly_hours_exceeded" in _codes(resp)


async def test_submit_locked_assignment(client, session, as_identity):
    await _seed(session)
    assignment = await session.get(Assignment, "a1")
    assignment.locked = True
    await session.commit()
    as_identity(_employee("u1"))

    resp = await client.post(
        "/workforce/api/me/swap-requests",
        json=_swap_body(kind="giveaway", target_date=None, target_shift_id=None),
    )

    assert resp.status_code == 422
    assert "assignment_locked" in _codes(resp)


async def test_submit_unknown_shift(client, session, as_identity):
    await _seed(session)
    as_identity(_employee("u1"))

    resp = await client.post(
        "/workforce/api/me/swap-requests",
        json=_swap_body(
            kind="giveaway", shift_id="ghost", target_date=None, target_shift_id=None
        ),
    )

    assert resp.status_code == 422
    codes = _codes(resp)
    assert {"assignment_missing", "shift_not_found"} <= codes


async def test_submit_against_superseded_publication_is_404(
    client, session, as_identity
):
    await _seed(session)
    session.add(
        Publication(
            id="pub_old",
            team_id="t1",
            session_id="s1",
            version=1,
            period_start=PERIOD_START,
            days=7,
            status="superseded",
            payload=_payload(),
            result_hash="h_old",
        )
    )
    await session.commit()
    as_identity(_employee("u1"))

    resp = await client.post(
        "/workforce/api/me/swap-requests",
        json=_swap_body(
            publication_id="pub_old",
            kind="giveaway",
            target_date=None,
            target_shift_id=None,
        ),
    )

    assert resp.status_code == 404


async def test_giveaway_with_target_fields_is_422(client, session, as_identity):
    await _seed(session)
    as_identity(_employee("u1"))

    resp = await client.post(
        "/workforce/api/me/swap-requests", json=_swap_body(kind="giveaway")
    )

    assert resp.status_code == 422
    assert resp.json()["detail"] == "invalid_swap_payload"


async def test_swap_without_target_shift_is_422(client, session, as_identity):
    await _seed(session)
    as_identity(_employee("u1"))

    resp = await client.post(
        "/workforce/api/me/swap-requests",
        json=_swap_body(target_date=None, target_shift_id=None),
    )

    assert resp.status_code == 422
    assert resp.json()["detail"] == "invalid_swap_payload"


async def test_my_swap_requests_include_both_directions(client, session, as_identity):
    await _seed(session)
    submitted = await _submit(client, as_identity)

    as_identity(_employee("u2"))
    body = (await client.get("/workforce/api/me/swap-requests")).json()
    assert [item["id"] for item in body["items"]] == [submitted["id"]]

    as_identity(_employee("u3"))
    body = (await client.get("/workforce/api/me/swap-requests")).json()
    assert body["items"] == []


async def test_target_accept_moves_to_pending_manager(client, session, as_identity):
    await _seed(session)
    submitted = await _submit(client, as_identity)

    as_identity(_employee("u2"))
    resp = await client.post(
        f"/workforce/api/swap-requests/{submitted['id']}/target-decision",
        json={"action": "accept", "note": "可以"},
    )

    assert resp.status_code == 200
    assert resp.json()["status"] == "pending_manager"
    assert (await session.get(SwapRequest, submitted["id"])).status == "pending_manager"
    notes = (
        await session.scalars(
            select(Notification).where(Notification.title == "换班待审批")
        )
    ).all()
    assert [note.user_id for note in notes] == ["u_mgr"]


async def test_target_reject_notifies_requester(client, session, as_identity):
    await _seed(session)
    submitted = await _submit(client, as_identity)

    as_identity(_employee("u2"))
    resp = await client.post(
        f"/workforce/api/swap-requests/{submitted['id']}/target-decision",
        json={"action": "reject", "note": "那天我有事"},
    )

    assert resp.status_code == 200
    assert resp.json()["status"] == "rejected"
    notes = (
        await session.scalars(
            select(Notification).where(Notification.title == "换班请求被拒绝")
        )
    ).all()
    assert [note.user_id for note in notes] == ["u1"]


async def test_non_target_decision_is_404(client, session, as_identity):
    await _seed(session)
    submitted = await _submit(client, as_identity)

    as_identity(_employee("u3"))
    resp = await client.post(
        f"/workforce/api/swap-requests/{submitted['id']}/target-decision",
        json={"action": "accept"},
    )

    assert resp.status_code == 404


async def test_cancel_only_by_requester_then_target_is_409(
    client, session, as_identity
):
    await _seed(session)
    submitted = await _submit(client, as_identity)

    as_identity(_employee("u2"))
    denied = await client.post(
        f"/workforce/api/me/swap-requests/{submitted['id']}/cancel"
    )
    assert denied.status_code == 404

    as_identity(_employee("u1"))
    resp = await client.post(
        f"/workforce/api/me/swap-requests/{submitted['id']}/cancel"
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "cancelled"
    assert (await session.get(SwapRequest, submitted["id"])).status == "cancelled"

    as_identity(_employee("u2"))
    late = await client.post(
        f"/workforce/api/swap-requests/{submitted['id']}/target-decision",
        json={"action": "accept"},
    )
    assert late.status_code == 409
    assert late.json()["detail"] == "swap_already_decided"


async def test_manager_approve_derives_new_version(client, session, as_identity):
    await _seed(session)
    submitted = await _pending_manager(client, as_identity)

    as_identity(Identity("u_mgr", "mgr", False))
    resp = await client.post(
        f"/workforce/api/swap-requests/{submitted['id']}/decision",
        json={"action": "approve"},
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "approved"
    assert body["version"] == 3
    new_id = body["publication_id"]

    old = await session.get(Publication, "pub1")
    assert old.status == "superseded"
    new = await session.get(Publication, new_id)
    assert new.status == "published"
    assert new.version == 3
    assert new.period_start == PERIOD_START

    rows = (
        await session.scalars(
            select(Assignment).where(Assignment.publication_id == new_id)
        )
    ).all()
    keys = {(row.employee_id, row.date, row.shift_id) for row in rows}
    assert keys == {
        ("e2", DAY0, "morning"),
        ("e1", DAY1, "evening"),
        ("e3", DAY0, "morning"),
        ("e5", DAY0, "cashier"),
    }
    payload_keys = {
        (item["employee_id"], date.fromisoformat(item["date"]), item["shift_id"])
        for item in new.payload["solution"]["assignments"]
    }
    assert payload_keys == keys

    confirmations = {
        row.employee_id: row.status
        for row in (
            await session.scalars(
                select(Confirmation).where(Confirmation.publication_id == new_id)
            )
        ).all()
    }
    assert confirmations["e1"] == "pending"
    assert confirmations["e2"] == "pending"
    assert confirmations["e3"] == "confirmed"

    notes = (await session.scalars(select(Notification))).all()
    by_user: dict[str, list[str]] = {}
    for note in notes:
        by_user.setdefault(note.user_id, []).append(note.title)
    assert "换班已批准" in by_user["u1"]
    assert "换班已批准" in by_user["u2"]
    assert "班表已更新" in by_user["u1"]
    assert "班表已更新" in by_user["u2"]

    actions = list(await session.scalars(select(AuditLog.action)))
    assert "swap.approve" in actions
    assert "publication.swap_revision" in actions


async def test_approve_after_version_changed_is_409(client, session, as_identity):
    await _seed(session)
    submitted = await _pending_manager(client, as_identity)

    session.add(
        Publication(
            id="pub2",
            team_id="t1",
            session_id="s1",
            version=3,
            period_start=PERIOD_START,
            days=7,
            status="published",
            payload={
                "problem": {"shifts": _shifts(), "constraints": []},
                "solution": {
                    "assignments": [
                        _assignment_row("e2", DAY1, "evening", "17:00", "21:00"),
                        _assignment_row("e3", DAY0, "morning", "09:00", "17:00"),
                        _assignment_row("e5", DAY0, "cashier", "09:00", "17:00"),
                    ]
                },
            },
            result_hash="h2",
        )
    )
    session.add_all(
        [
            Assignment(
                id="b2",
                publication_id="pub2",
                employee_id="e2",
                date=DAY1,
                shift_id="evening",
                start_time="17:00",
                end_time="21:00",
            ),
            Assignment(
                id="b3",
                publication_id="pub2",
                employee_id="e3",
                date=DAY0,
                shift_id="morning",
                start_time="09:00",
                end_time="17:00",
            ),
            Assignment(
                id="b5",
                publication_id="pub2",
                employee_id="e5",
                date=DAY0,
                shift_id="cashier",
                start_time="09:00",
                end_time="17:00",
            ),
        ]
    )
    old = await session.get(Publication, "pub1")
    old.status = "superseded"
    await session.commit()

    as_identity(Identity("u_mgr", "mgr", False))
    resp = await client.post(
        f"/workforce/api/swap-requests/{submitted['id']}/decision",
        json={"action": "approve"},
    )

    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "swap_stale"
    assert (await session.get(SwapRequest, submitted["id"])).status == "pending_manager"


async def test_manager_reject_requires_note(client, session, as_identity):
    await _seed(session)
    submitted = await _pending_manager(client, as_identity)

    as_identity(Identity("u_mgr", "mgr", False))
    missing = await client.post(
        f"/workforce/api/swap-requests/{submitted['id']}/decision",
        json={"action": "reject", "note": ""},
    )
    assert missing.status_code == 422
    assert missing.json()["detail"] == "decision_note_required"

    resp = await client.post(
        f"/workforce/api/swap-requests/{submitted['id']}/decision",
        json={"action": "reject", "note": "人手不足"},
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "rejected"
    assert (await session.get(Publication, "pub1")).status == "published"
    assert (await session.get(SwapRequest, submitted["id"])).status == "rejected"


async def test_cross_team_approval_is_404(client, session, as_identity):
    await _seed(session)
    session.add(
        SwapRequest(
            id="sw_t2",
            team_id="t2",
            publication_id="pub_t2",
            kind="giveaway",
            requester_id="x1",
            target_employee_id="x2",
            date=DAY0,
            shift_id="morning",
            status="pending_manager",
        )
    )
    await session.commit()

    as_identity(Identity("u_mgr", "mgr", False))
    resp = await client.post(
        "/workforce/api/swap-requests/sw_t2/decision", json={"action": "approve"}
    )

    assert resp.status_code == 404


async def test_approve_conflict_returns_409(
    client, session, as_identity, monkeypatch
):
    await _seed(session)
    submitted = await _pending_manager(client, as_identity)

    async def boom(*args, **kwargs):
        raise IntegrityError("INSERT", {}, Exception("duplicate"))

    monkeypatch.setattr(revisions, "derive_publication", boom)

    as_identity(Identity("u_mgr", "mgr", False))
    resp = await client.post(
        f"/workforce/api/swap-requests/{submitted['id']}/decision",
        json={"action": "approve"},
    )

    assert resp.status_code == 409
    assert resp.json()["detail"] == "swap_conflict"
    assert (await session.get(SwapRequest, submitted["id"])).status == "pending_manager"
    assert (await session.get(Publication, "pub1")).status == "published"


async def test_derive_publication_returns_none_without_real_change(session):
    await _seed(session)
    publication = await session.get(Publication, "pub1")

    result = await revisions.derive_publication(
        session,
        publication,
        revisions.RevisionChange(
            remove=(("e9", DAY0, "morning"),),
            add=(("e1", DAY0, "morning", "09:00", "17:00"),),
        ),
        published_by="u_mgr",
    )

    assert result is None
    assert publication.status == "published"
