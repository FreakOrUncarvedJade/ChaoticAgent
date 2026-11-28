from datetime import date, datetime, timedelta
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
DAY2 = PERIOD_START + timedelta(days=2)


def _shifts() -> list[dict]:
    return [
        {"id": "morning", "start": "09:00", "end": "17:00", "demand": 2},
        {
            "id": "cashier",
            "start": "09:00",
            "end": "17:00",
            "demand": 1,
            "required_skills": ["收银"],
        },
    ]


def _assignment_row(employee_id: str, day: date, shift_id: str) -> dict:
    return {
        "employee_id": employee_id,
        "date": day.isoformat(),
        "shift_id": shift_id,
        "start_time": "09:00",
        "end_time": "17:00",
    }


def _payload(shifts: list[dict], assignments: list[dict]) -> dict:
    return {
        "problem": {"shifts": shifts, "constraints": []},
        "solution": {"assignments": assignments},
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
                hourly_cost=20,
            ),
            Employee(
                id="e2",
                user_id="u2",
                team_id="t1",
                employee_no="E2",
                display_name="李四",
                hourly_cost=10,
            ),
            Employee(
                id="e3",
                user_id="u3",
                team_id="t1",
                employee_no="E3",
                display_name="王五",
                skills=["收银"],
                hourly_cost=15,
            ),
            Employee(
                id="e4",
                user_id="u4",
                team_id="t1",
                employee_no="E4",
                display_name="赵六",
                skills=["收银"],
                hourly_cost=7,
                active=False,
            ),
            Employee(
                id="e5",
                user_id="u5",
                team_id="t1",
                employee_no="E5",
                display_name="孙七",
                hourly_cost=9,
            ),
            Employee(
                id="e6",
                user_id="u6",
                team_id="t1",
                employee_no="E6",
                display_name="周八",
                skills=["收银"],
                hourly_cost=5,
            ),
            Employee(
                id="e7",
                user_id="u7",
                team_id="t1",
                employee_no="E7",
                display_name="吴九",
                skills=["收银"],
                hourly_cost=8,
            ),
            Employee(
                id="e8",
                user_id="u8",
                team_id="t1",
                employee_no="E8",
                display_name="郑十",
                skills=["收银"],
                hourly_cost=9,
                max_weekly_hours=8,
            ),
        ]
    )
    session.add(
        Publication(
            id="pub1",
            team_id="t1",
            session_id="s1",
            version=1,
            period_start=PERIOD_START,
            days=7,
            status="published",
            payload=_payload(
                _shifts(),
                [
                    _assignment_row("e1", DAY0, "morning"),
                    _assignment_row("e2", DAY0, "morning"),
                    _assignment_row("e8", DAY2, "morning"),
                ],
            ),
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
                date=DAY0,
                shift_id="morning",
                start_time="09:00",
                end_time="17:00",
            ),
            Assignment(
                id="a8",
                publication_id="pub1",
                employee_id="e8",
                date=DAY2,
                shift_id="morning",
                start_time="09:00",
                end_time="17:00",
            ),
            Confirmation(publication_id="pub1", employee_id="e1", status="confirmed"),
            Confirmation(publication_id="pub1", employee_id="e2", status="confirmed"),
            Confirmation(publication_id="pub1", employee_id="e8", status="confirmed"),
            Availability(
                id="av3",
                employee_id="e3",
                start_date=DAY0,
                end_date=DAY0,
                kind="unavailable",
                status="active",
            ),
        ]
    )
    await session.commit()


async def test_gaps_lists_only_positive_gaps(client, session):
    await _seed(session)

    resp = await client.get("/workforce/api/publications/pub1/gaps")

    assert resp.status_code == 200
    body = resp.json()
    assert body["publication"] == {"id": "pub1", "version": 1}
    assert body["basis"] == "shift_demand"
    assert all(item["gap"] > 0 for item in body["items"])
    cashier = next(
        item
        for item in body["items"]
        if item["date"] == DAY0.isoformat() and item["shift_id"] == "cashier"
    )
    assert cashier["demand"] == 1
    assert cashier["assigned"] == 0
    assert cashier["gap"] == 1
    assert cashier["required_skills"] == ["收银"]
    assert cashier["start_time"] == "09:00"
    assert not any(
        item["date"] == DAY0.isoformat() and item["shift_id"] == "morning"
        for item in body["items"]
    )


async def test_gaps_empty_when_fully_covered(client, session):
    await _seed(session)
    session.add(
        Publication(
            id="pub_ok",
            team_id="t1",
            session_id="s2",
            version=1,
            period_start=DAY0 + timedelta(days=14),
            days=1,
            status="published",
            payload=_payload(
                [{"id": "morning", "start": "09:00", "end": "17:00", "demand": 1}],
                [_assignment_row("e1", DAY0 + timedelta(days=14), "morning")],
            ),
            result_hash="h_ok",
        )
    )
    session.add(
        Assignment(
            id="ok1",
            publication_id="pub_ok",
            employee_id="e1",
            date=DAY0 + timedelta(days=14),
            shift_id="morning",
            start_time="09:00",
            end_time="17:00",
        )
    )
    await session.commit()

    body = (await client.get("/workforce/api/publications/pub_ok/gaps")).json()

    assert body["items"] == []


async def test_candidates_order_and_reasons(client, session):
    await _seed(session)

    resp = await client.get(
        "/workforce/api/publications/pub1/gaps/candidates",
        params={"date": DAY0.isoformat(), "shift_id": "cashier"},
    )

    assert resp.status_code == 200
    body = resp.json()
    assert [item["employee_id"] for item in body["items"]] == ["e6", "e7"]
    assert body["items"][0]["weekly_hours"] == 0.0
    assert body["items"][0]["hours_after"] == 8.0
    assert body["items"][0]["cost_delta"] == 40.0
    assert body["items"][1]["cost_delta"] == 64.0

    excluded = {item["employee_id"]: item["reason"] for item in body["excluded"]}
    assert "当天已有其它班次" in excluded["e1"]
    assert "当天已有其它班次" in excluded["e2"]
    assert "当天不可用" in excluded["e3"]
    assert "已停用" in excluded["e4"]
    assert "缺少技能" in excluded["e5"]
    assert "超过上限" in excluded["e8"]


async def test_fill_creates_new_version(client, session):
    await _seed(session)

    resp = await client.post(
        "/workforce/api/publications/pub1/gaps/fill",
        json={"date": DAY0.isoformat(), "shift_id": "cashier", "employee_id": "e6"},
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["version"] == 2
    assert body["employee_id"] == "e6"

    old = await session.get(Publication, "pub1")
    assert old.status == "superseded"
    new = await session.get(Publication, body["publication_id"])
    assert new.status == "published"
    assert new.version == 2

    rows = (
        await session.scalars(
            select(Assignment).where(Assignment.publication_id == new.id)
        )
    ).all()
    assert any(
        row.employee_id == "e6" and row.date == DAY0 and row.shift_id == "cashier"
        for row in rows
    )
    payload_keys = {
        (item["employee_id"], item["date"], item["shift_id"])
        for item in new.payload["solution"]["assignments"]
    }
    assert ("e6", DAY0.isoformat(), "cashier") in payload_keys

    confirmation = await session.get(
        Confirmation, {"publication_id": new.id, "employee_id": "e6"}
    )
    assert confirmation is not None
    assert confirmation.status == "pending"

    notes = (
        await session.scalars(
            select(Notification).where(Notification.user_id == "u6")
        )
    ).all()
    assert [note.title for note in notes] == ["班表已更新"]
    actions = list(await session.scalars(select(AuditLog.action)))
    assert "publication.gap_fill" in actions


async def test_fill_again_is_gap_filled(client, session):
    await _seed(session)
    filled = (
        await client.post(
            "/workforce/api/publications/pub1/gaps/fill",
            json={"date": DAY0.isoformat(), "shift_id": "cashier", "employee_id": "e6"},
        )
    ).json()

    resp = await client.post(
        f"/workforce/api/publications/{filled['publication_id']}/gaps/fill",
        json={"date": DAY0.isoformat(), "shift_id": "cashier", "employee_id": "e7"},
    )

    assert resp.status_code == 409
    assert resp.json()["detail"] == "gap_filled"


async def test_fill_ineligible_is_422(client, session):
    await _seed(session)
    filled = (
        await client.post(
            "/workforce/api/publications/pub1/gaps/fill",
            json={"date": DAY0.isoformat(), "shift_id": "cashier", "employee_id": "e6"},
        )
    ).json()

    resp = await client.post(
        f"/workforce/api/publications/{filled['publication_id']}/gaps/fill",
        json={"date": DAY1.isoformat(), "shift_id": "cashier", "employee_id": "e5"},
    )

    assert resp.status_code == 422
    detail = resp.json()["detail"]
    assert detail["code"] == "not_eligible"
    assert {item["code"] for item in detail["violations"]} == {"skill_mismatch"}


async def test_gaps_permissions(client, session, as_identity):
    await _seed(session)

    as_identity(Identity("u1", "E1", False))
    denied = await client.get("/workforce/api/publications/pub1/gaps")
    assert denied.status_code == 404

    as_identity(Identity("u_stranger", "x", False))
    other = await client.get("/workforce/api/publications/pub1/gaps")
    assert other.status_code == 404


async def test_interval_demand_has_no_items(client, session):
    await _seed(session)
    session.add(
        Publication(
            id="pub_interval",
            team_id="t1",
            session_id="s3",
            version=1,
            period_start=DAY0 + timedelta(days=21),
            days=1,
            status="published",
            payload={
                "problem": {
                    "shifts": [{"id": "morning", "start": "09:00", "end": "17:00"}],
                    "demand_intervals": [
                        {"start": "09:00", "end": "12:00", "demand": 2}
                    ],
                },
                "solution": {"assignments": []},
            },
            result_hash="h_int",
        )
    )
    await session.commit()

    body = (await client.get("/workforce/api/publications/pub_interval/gaps")).json()

    assert body["basis"] == "interval_demand"
    assert body["items"] == []


async def test_summary_counts_pending_swaps(client, session):
    await _seed(session)
    session.add_all(
        [
            SwapRequest(
                id="sw_manager",
                team_id="t1",
                publication_id="pub1",
                kind="giveaway",
                requester_id="e1",
                target_employee_id="e6",
                date=DAY0,
                shift_id="morning",
                status="pending_manager",
            ),
            SwapRequest(
                id="sw_target",
                team_id="t1",
                publication_id="pub1",
                kind="giveaway",
                requester_id="e2",
                target_employee_id="e6",
                date=DAY0,
                shift_id="morning",
                status="pending_target",
            ),
        ]
    )
    await session.commit()

    body = (await client.get("/workforce/api/operations/summary")).json()

    t1 = next(item for item in body["items"] if item["team_id"] == "t1")
    assert t1["pending_swaps"] == 1
