from datetime import UTC, date, datetime

import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy import event, select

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
    Team,
    TeamManager,
)


@pytest.fixture
async def client(session):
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
    session.add(Team(id="t1", name="A店"))
    session.add(Team(id="t2", name="B店"))
    session.add(Team(id="t3", name="停用店", active=False))
    session.add(TeamManager(team_id="t1", user_id="u_mgr"))
    session.add(
        Publication(
            id="pub_t1",
            team_id="t1",
            session_id="s1",
            version=2,
            period_start=date(2026, 12, 7),
            days=7,
            status="published",
            result_hash="h1",
        )
    )
    session.add(
        Publication(
            id="pub_t1_old",
            team_id="t1",
            session_id="s0",
            version=1,
            period_start=date(2026, 12, 7),
            days=7,
            status="superseded",
            result_hash="h0",
        )
    )
    session.add(
        Publication(
            id="pub_t2",
            team_id="t2",
            session_id="s2",
            version=1,
            period_start=date(2026, 12, 7),
            days=7,
            status="published",
            result_hash="h2",
        )
    )
    session.add(Employee(id="e1", user_id="u1", team_id="t1", employee_no="E1", display_name="张三"))
    session.add(Employee(id="e2", user_id="u2", team_id="t1", employee_no="E2", display_name="李四"))
    session.add(Employee(id="e3", team_id="t2", employee_no="E3", display_name="王五"))
    session.add(Employee(id="e4", team_id="t2", employee_no="E4", display_name="赵六"))
    for pub, emp, status in [
        ("pub_t1", "e1", "pending"),
        ("pub_t1", "e2", "confirmed"),
        ("pub_t2", "e3", "declined"),
        ("pub_t2", "e4", "declined"),
    ]:
        session.add(Confirmation(publication_id=pub, employee_id=emp, status=status))
    await session.commit()


async def test_manager_summary_only_managed_active_teams(client, session, as_identity):
    await _seed(session)
    as_identity(Identity("u_mgr", "mgr", False))
    resp = await client.get("/workforce/api/operations/summary")
    assert resp.status_code == 200
    body = resp.json()
    assert [item["team_id"] for item in body["items"]] == ["t1"]
    assert body["items"][0]["publication"]["version"] == 2
    assert body["items"][0]["counts"] == {
        "pending": 1,
        "confirmed": 1,
        "declined": 0,
        "total": 2,
    }


async def test_admin_summary_sorted_by_action_needed(client, session):
    await _seed(session)
    resp = await client.get("/workforce/api/operations/summary")
    assert resp.status_code == 200
    assert [item["team_id"] for item in resp.json()["items"]] == ["t2", "t1"]


async def test_summary_employee_forbidden(client, session, as_identity):
    await _seed(session)
    as_identity(Identity("u_emp", "E9", False))
    resp = await client.get("/workforce/api/operations/summary")
    assert resp.status_code == 403


async def test_summary_without_publication_is_empty(client, session):
    session.add(Team(id="t9", name="新店"))
    await session.commit()
    resp = await client.get("/workforce/api/operations/summary")
    assert resp.status_code == 200
    item = resp.json()["items"][0]
    assert item["publication"] is None
    assert item["counts"] == {"pending": 0, "confirmed": 0, "declined": 0, "total": 0}


async def test_summary_ignores_superseded(client, session):
    await _seed(session)
    session.add(Confirmation(publication_id="pub_t1_old", employee_id="e1", status="pending"))
    await session.commit()
    resp = await client.get("/workforce/api/operations/summary")
    t1 = next(item for item in resp.json()["items"] if item["team_id"] == "t1")
    assert t1["counts"]["total"] == 2


async def test_remind_default_pending_only(client, session, as_identity):
    await _seed(session)
    as_identity(Identity("u_mgr", "mgr", False))
    resp = await client.post("/workforce/api/publications/pub_t1/reminders", json={})
    assert resp.status_code == 200
    assert resp.json()["reminded"] == 1
    assert resp.json()["skipped_no_account"] == 0
    assert "A店" in resp.json()["message"]
    notes = (await session.scalars(select(Notification).where(Notification.type == "reminder"))).all()
    assert [note.user_id for note in notes] == ["u1"]
    audits = (await session.scalars(select(AuditLog))).all()
    assert [(row.action, row.entity_id) for row in audits] == [("publication.remind", "pub_t1")]


async def test_remind_skips_employee_without_account(client, session, as_identity):
    await _seed(session)
    employee = await session.get(Employee, "e1")
    employee.user_id = None
    await session.commit()
    as_identity(Identity("u_mgr", "mgr", False))
    resp = await client.post("/workforce/api/publications/pub_t1/reminders", json={})
    assert resp.status_code == 200
    assert resp.json()["reminded"] == 0
    assert resp.json()["skipped_no_account"] == 1


async def test_remind_with_explicit_ids_and_repeat(client, session, as_identity):
    await _seed(session)
    as_identity(Identity("u_mgr", "mgr", False))
    first = await client.post(
        "/workforce/api/publications/pub_t1/reminders",
        json={"employee_ids": ["e1", "e2", "e_other"]},
    )
    second = await client.post(
        "/workforce/api/publications/pub_t1/reminders",
        json={"employee_ids": ["e1"]},
    )
    assert first.json()["reminded"] == 1
    assert second.json()["reminded"] == 1
    notes = (await session.scalars(select(Notification).where(Notification.type == "reminder"))).all()
    assert len(notes) == 2


async def test_remind_other_team_is_404(client, session, as_identity):
    await _seed(session)
    as_identity(Identity("u_mgr", "mgr", False))
    resp = await client.post("/workforce/api/publications/pub_t2/reminders", json={})
    assert resp.status_code == 404


async def _seed_assignments(session):
    session.add(Assignment(id="a1", publication_id="pub_t1", employee_id="e1",
                           date=date(2026, 12, 7), shift_id="morning", start_time="08:00", end_time="16:00"))
    session.add(Assignment(id="a2", publication_id="pub_t1", employee_id="e2",
                           date=date(2026, 12, 7), shift_id="evening", start_time="16:00", end_time="00:00"))
    employee = await session.get(Employee, "e2")
    employee.display_name = '李四,"测试"'
    confirmation = await session.get(Confirmation, {"publication_id": "pub_t1", "employee_id": "e2"})
    confirmation.status = "declined"
    confirmation.reason = "时间冲突, 需要换班"
    await session.commit()


async def test_csv_has_bom_headers_and_rows(client, session, as_identity):
    await _seed(session)
    await _seed_assignments(session)
    as_identity(Identity("u_mgr", "mgr", False))
    resp = await client.get("/workforce/api/publications/pub_t1/export.csv")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/csv")
    assert "attachment" in resp.headers["content-disposition"]
    assert resp.content.startswith(b"\xef\xbb\xbf")
    lines = resp.text.lstrip("\ufeff").splitlines()
    assert lines[0] == "员工工号,员工姓名,日期,班次,开始时间,结束时间,确认状态,拒绝原因"
    assert lines[1].startswith("E1,张三,2026-12-07,morning,08:00,16:00,待确认")
    assert '"李四,""测试"""' in lines[2]
    assert '"时间冲突, 需要换班"' in lines[2]


async def test_csv_other_team_is_404(client, session, as_identity):
    await _seed(session)
    as_identity(Identity("u_mgr", "mgr", False))
    resp = await client.get("/workforce/api/publications/pub_t2/export.csv")
    assert resp.status_code == 404


async def test_summary_cost_matches_publication_analytics(client, session):
    await _seed(session)
    employee = await session.get(Employee, "e1")
    employee.hourly_cost = 20
    session.add(
        Assignment(
            id="c1",
            publication_id="pub_t1",
            employee_id="e1",
            date=date(2026, 12, 7),
            shift_id="morning",
            start_time="09:00",
            end_time="17:00",
        )
    )
    await session.commit()

    summary = (await client.get("/workforce/api/operations/summary")).json()
    t1 = next(item for item in summary["items"] if item["team_id"] == "t1")
    analytics = (
        await client.get("/workforce/api/publications/pub_t1/analytics")
    ).json()
    assert t1["cost"] == {
        "total": analytics["cost"]["total"],
        "hours": analytics["cost"]["hours"],
        "missing_hourly_cost_count": len(analytics["cost"]["missing_hourly_cost"]),
    }
    assert t1["cost"]["total"] == 160.0


async def test_summary_cost_is_null_without_publication(client, session):
    session.add(Team(id="t9", name="新店"))
    await session.commit()
    summary = (await client.get("/workforce/api/operations/summary")).json()
    item = next(item for item in summary["items"] if item["team_id"] == "t9")
    assert item["cost"] is None


async def test_summary_cost_counts_missing_hourly_cost(client, session):
    await _seed(session)
    session.add(
        Assignment(
            id="c2",
            publication_id="pub_t1",
            employee_id="e2",
            date=date(2026, 12, 7),
            shift_id="evening",
            start_time="16:00",
            end_time="00:00",
        )
    )
    await session.commit()

    summary = (await client.get("/workforce/api/operations/summary")).json()
    t1 = next(item for item in summary["items"] if item["team_id"] == "t1")
    assert t1["cost"]["missing_hourly_cost_count"] == 1
    assert t1["cost"]["total"] == 0.0


async def test_summary_query_count_does_not_grow_with_teams(
    client, session, engine
):
    await _seed(session)
    for assignment_id, publication_id, employee_id in [
        ("qc1", "pub_t1", "e1"),
        ("qc2", "pub_t2", "e3"),
    ]:
        session.add(
            Assignment(
                id=assignment_id,
                publication_id=publication_id,
                employee_id=employee_id,
                date=date(2026, 12, 7),
                shift_id="morning",
                start_time="09:00",
                end_time="17:00",
            )
        )
    await session.commit()
    statements: list[str] = []

    def _before(_conn, _cursor, statement, _parameters, _context, _many):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", _before)
    try:
        await client.get("/workforce/api/operations/summary")
        baseline = len(statements)

        for index in range(3):
            team_id = f"tx{index}"
            session.add(Team(id=team_id, name=f"X店{index}"))
            session.add(
                Publication(
                    id=f"pub_{team_id}",
                    team_id=team_id,
                    session_id=f"sx{index}",
                    version=1,
                    period_start=date(2026, 12, 7),
                    days=7,
                    status="published",
                    result_hash=f"hx{index}",
                )
            )
            session.add(
                Employee(
                    id=f"te{index}",
                    team_id=team_id,
                    employee_no=f"TX{index}",
                    display_name=f"临时{index}",
                    hourly_cost=10,
                )
            )
            session.add(
                Assignment(
                    id=f"ta{index}",
                    publication_id=f"pub_{team_id}",
                    employee_id=f"te{index}",
                    date=date(2026, 12, 7),
                    shift_id="morning",
                    start_time="09:00",
                    end_time="17:00",
                )
            )
        await session.commit()

        statements.clear()
        await client.get("/workforce/api/operations/summary")
        assert len(statements) == baseline
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", _before)


async def test_summary_uses_the_newest_published_version(client, session):
    await _seed(session)
    employee = await session.get(Employee, "e1")
    employee.hourly_cost = 20
    session.add(
        Publication(
            id="pub_t1_v3",
            team_id="t1",
            session_id="s3",
            version=3,
            period_start=date(2026, 12, 14),
            days=7,
            status="published",
            result_hash="h3",
            published_at=datetime(2030, 1, 1, tzinfo=UTC),
        )
    )
    session.add(
        Assignment(
            id="c3",
            publication_id="pub_t1_v3",
            employee_id="e1",
            date=date(2026, 12, 14),
            shift_id="morning",
            start_time="09:00",
            end_time="17:00",
        )
    )
    await session.commit()

    summary = (await client.get("/workforce/api/operations/summary")).json()
    t1 = next(item for item in summary["items"] if item["team_id"] == "t1")
    assert t1["publication"]["id"] == "pub_t1_v3"
    assert t1["cost"] == {
        "total": 160.0,
        "hours": 8.0,
        "missing_hourly_cost_count": 0,
    }
