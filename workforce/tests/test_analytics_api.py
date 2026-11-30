from datetime import date, timedelta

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
    Employee,
    Publication,
    Team,
    TeamManager,
)

PERIOD_START = date(2026, 12, 7)  # Monday
MORNING = {"id": "morning", "start": "09:00", "end": "17:00", "demand": 1}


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


def _payload(shifts: list[dict], constraints: list[dict] | None = None) -> dict:
    return {
        "problem": {"shifts": shifts, "constraints": constraints or []},
        "solution": {"assignments": []},
    }


async def _seed(
    session,
    *,
    shifts: list[dict] | None = None,
    constraints: list[dict] | None = None,
) -> None:
    session.add(Team(id="t1", name="A店"))
    session.add(Team(id="t2", name="B店"))
    session.add(TeamManager(team_id="t1", user_id="u_mgr"))
    session.add(
        Employee(
            id="e1",
            user_id="u1",
            team_id="t1",
            employee_no="E1",
            display_name="张三",
            hourly_cost=20,
            max_weekly_hours=40,
        )
    )
    session.add(
        Employee(
            id="e2",
            user_id="u2",
            team_id="t1",
            employee_no="E2",
            display_name="李四",
            hourly_cost=0,
        )
    )
    payload = _payload(shifts or [MORNING], constraints)
    for publication_id, version, status, hash_ in [
        ("pub_v2", 2, "published", "h2"),
        ("pub_v1", 1, "superseded", "h1"),
    ]:
        session.add(
            Publication(
                id=publication_id,
                team_id="t1",
                session_id="s1",
                version=version,
                period_start=PERIOD_START,
                days=7,
                status=status,
                payload=payload,
                result_hash=hash_,
            )
        )
    session.add(
        Publication(
            id="pub_t2",
            team_id="t2",
            session_id="s2",
            version=1,
            period_start=PERIOD_START,
            days=7,
            status="published",
            payload=payload,
            result_hash="h3",
        )
    )
    await session.commit()


def _assignment(
    assignment_id: str,
    *,
    publication_id: str = "pub_v2",
    employee_id: str = "e1",
    day_offset: int = 0,
    shift_id: str = "morning",
    start: str = "09:00",
    end: str = "17:00",
) -> Assignment:
    return Assignment(
        id=assignment_id,
        publication_id=publication_id,
        employee_id=employee_id,
        date=PERIOD_START + timedelta(days=day_offset),
        shift_id=shift_id,
        start_time=start,
        end_time=end,
    )


async def test_admin_can_query_any_team(client, session):
    await _seed(session)
    resp = await client.get("/workforce/api/publications/pub_t2/analytics")
    assert resp.status_code == 200


async def test_manager_can_only_query_own_team(client, session, as_identity):
    await _seed(session)
    as_identity(Identity("u_mgr", "mgr", False))
    own = await client.get("/workforce/api/publications/pub_v2/analytics")
    other = await client.get("/workforce/api/publications/pub_t2/analytics")
    assert own.status_code == 200
    assert other.status_code == 404


async def test_employee_is_404(client, session, as_identity):
    await _seed(session)
    as_identity(Identity("u1", "E1", False))
    resp = await client.get("/workforce/api/publications/pub_v2/analytics")
    assert resp.status_code == 404


async def test_unknown_publication_is_404(client, session):
    resp = await client.get("/workforce/api/publications/missing/analytics")
    assert resp.status_code == 404


async def test_cost_uses_hours_and_night_shift(client, session):
    await _seed(
        session,
        shifts=[
            MORNING,
            {"id": "night", "start": "22:00", "end": "06:00", "demand": 1},
        ],
    )
    session.add(_assignment("a1"))
    session.add(
        _assignment("a2", day_offset=1, shift_id="night", start="22:00", end="06:00")
    )
    await session.commit()

    body = (await client.get("/workforce/api/publications/pub_v2/analytics")).json()

    assert body["cost"]["hours"] == 16.0
    assert body["cost"]["total"] == 320.0
    assert body["cost"]["by_employee"][0]["hours"] == 16.0


async def test_missing_hourly_cost_is_excluded_from_total(client, session):
    await _seed(session)
    session.add(_assignment("a1"))
    session.add(_assignment("a2", employee_id="e2", shift_id="evening"))
    await session.commit()

    body = (await client.get("/workforce/api/publications/pub_v2/analytics")).json()

    assert body["cost"]["total"] == 160.0
    assert body["cost"]["missing_hourly_cost"] == [
        {"employee_id": "e2", "employee_no": "E2", "employee_name": "李四"}
    ]
    assert body["cost"]["by_employee"][0]["employee_id"] == "e1"


async def test_breakdowns_and_sorting(client, session):
    await _seed(
        session,
        shifts=[
            MORNING,
            {"id": "evening", "start": "17:00", "end": "21:00", "demand": 1},
        ],
    )
    employee = await session.get(Employee, "e2")
    employee.hourly_cost = 30
    session.add(_assignment("a1"))
    session.add(_assignment("a2", employee_id="e2", shift_id="evening", start="17:00", end="21:00"))
    session.add(_assignment("a3", day_offset=1))
    await session.commit()

    body = (await client.get("/workforce/api/publications/pub_v2/analytics")).json()

    assert [row["employee_id"] for row in body["cost"]["by_employee"]] == ["e1", "e2"]
    assert [row["shift_id"] for row in body["cost"]["by_shift"]] == ["morning", "evening"]
    assert body["cost"]["by_date"][0] == {
        "date": "2026-12-07",
        "hours": 12.0,
        "cost": 280.0,
    }
    assert body["cost"]["total"] == 440.0


async def test_coverage_uses_demand_by_weekday_and_signs(client, session):
    await _seed(
        session,
        shifts=[
            {
                "id": "morning",
                "start": "09:00",
                "end": "17:00",
                "demand": 1,
                "demand_by_weekday": {"0": 2},
            }
        ],
    )
    session.add(_assignment("a1"))
    session.add(_assignment("a2", day_offset=1))
    session.add(_assignment("a3", employee_id="e2", day_offset=1))
    await session.commit()

    body = (await client.get("/workforce/api/publications/pub_v2/analytics")).json()
    items = {row["date"]: row for row in body["coverage"]["items"]}

    assert items["2026-12-07"]["demand"] == 2
    assert items["2026-12-07"]["assigned"] == 1
    assert items["2026-12-07"]["gap"] == 1
    assert items["2026-12-08"]["demand"] == 1
    assert items["2026-12-08"]["assigned"] == 2
    assert items["2026-12-08"]["gap"] == -1
    # 12-07 缺口 1，12-08 超员 1，其余 5 天各缺口 1；超员不抵消缺口。
    assert body["coverage"]["total_gap"] == 6


async def test_interval_demand_basis_skips_shift_level_gap(client, session):
    await _seed(
        session,
        constraints=[
            {"type": "coverage", "level": "hard", "params": {"source": "interval_demand"}}
        ],
    )
    session.add(_assignment("a1"))
    await session.commit()

    body = (await client.get("/workforce/api/publications/pub_v2/analytics")).json()

    assert body["coverage"]["basis"] == "interval_demand"
    assert body["coverage"]["items"] == []
    assert body["coverage"]["total_gap"] == 0


async def test_unconfigured_shift_is_reported(client, session):
    await _seed(
        session,
        shifts=[
            MORNING,
            {"id": "broken", "start": "09:00", "end": "17:00", "demand": "many"},
        ],
    )

    body = (await client.get("/workforce/api/publications/pub_v2/analytics")).json()

    assert body["coverage"]["unconfigured_shifts"] == ["broken"]
    assert {row["shift_id"] for row in body["coverage"]["items"]} == {"morning"}


async def test_coverage_honours_min_by_shift_floor(client, session):
    await _seed(
        session,
        shifts=[{"id": "morning", "start": "09:00", "end": "17:00", "demand": 1}],
        constraints=[
            {"type": "coverage", "level": "hard", "params": {"min_by_shift": {"morning": 3}}}
        ],
    )
    session.add(_assignment("a1"))
    await session.commit()

    body = (await client.get("/workforce/api/publications/pub_v2/analytics")).json()

    first = body["coverage"]["items"][0]
    assert first["demand"] == 3
    assert first["gap"] == 2
    assert body["coverage"]["total_gap"] == 2 + 6 * 3


async def test_interval_demand_detected_from_declared_intervals(client, session):
    await _seed(session)
    publication = await session.get(Publication, "pub_v2")
    publication.payload = {
        "problem": {
            "shifts": [MORNING],
            "constraints": [],
            "demand_intervals": [{"weekday": 0, "start": "09:00", "end": "17:00", "agents_required": 2}],
        },
        "solution": {"assignments": []},
    }
    await session.commit()

    body = (await client.get("/workforce/api/publications/pub_v2/analytics")).json()

    assert body["coverage"]["basis"] == "interval_demand"


async def test_overtime_only_warns_for_complete_weeks(client, session):
    await _seed(session)
    # 上限压到 32h，使“截断周”用例的 40h 在守卫失效时必然报警，测试才有判别力。
    employee = await session.get(Employee, "e1")
    employee.max_weekly_hours = 32
    for offset in range(6):
        session.add(_assignment(f"ot{offset}", day_offset=offset))
    session.add(
        Publication(
            id="pub_mid",
            team_id="t1",
            session_id="s3",
            version=1,
            period_start=date(2026, 12, 9),
            days=5,
            status="published",
            payload=_payload([MORNING]),
            result_hash="h4",
        )
    )
    for offset in range(5):
        session.add(
            _assignment(f"mid{offset}", publication_id="pub_mid", day_offset=2 + offset)
        )
    await session.commit()

    full = (await client.get("/workforce/api/publications/pub_v2/analytics")).json()
    assert full["coverage"]["overtime_warnings"] == [
        {
            "employee_id": "e1",
            "employee_no": "E1",
            "employee_name": "张三",
            "week_start": "2026-12-07",
            "hours": 48.0,
            "max_weekly_hours": 32.0,
        }
    ]

    partial = (await client.get("/workforce/api/publications/pub_mid/analytics")).json()
    assert partial["coverage"]["overtime_warnings"] == []


async def test_previous_version_deltas(client, session):
    await _seed(session)
    session.add(_assignment("v1a", publication_id="pub_v1"))
    session.add(_assignment("v2a"))
    session.add(_assignment("v2b", day_offset=1))
    await session.commit()

    body = (await client.get("/workforce/api/publications/pub_v2/analytics")).json()

    assert body["previous"] == {
        "publication_id": "pub_v1",
        "version": 1,
        "cost_delta": 160.0,
        "hours_delta": 8.0,
        "total_gap_delta": -1,
    }


async def test_first_version_has_no_previous(client, session):
    await _seed(session)
    body = (await client.get("/workforce/api/publications/pub_t2/analytics")).json()
    assert body["previous"] is None


async def test_superseded_publication_is_queryable(client, session):
    await _seed(session)
    resp = await client.get("/workforce/api/publications/pub_v1/analytics")
    assert resp.status_code == 200
    assert resp.json()["publication"]["status"] == "superseded"


async def test_empty_schedule_reports_full_demand_gap(client, session):
    await _seed(session)

    body = (await client.get("/workforce/api/publications/pub_v2/analytics")).json()

    assert body["cost"]["total"] == 0
    assert body["cost"]["by_employee"] == []
    assert len(body["coverage"]["items"]) == 7
    assert all(row["assigned"] == 0 and row["gap"] == 1 for row in body["coverage"]["items"])
    assert body["coverage"]["total_gap"] == 7


async def test_accepts_times_the_dsl_accepts(client, session):
    await _seed(session, shifts=[{"id": "morning", "start": "8:00", "end": "17:00", "demand": 1}])
    session.add(_assignment("a1", start="8:00"))
    await session.commit()

    resp = await client.get("/workforce/api/publications/pub_v2/analytics")

    assert resp.status_code == 200
    assert resp.json()["cost"]["hours"] == 9.0


async def test_invalid_shift_time_is_500(client, session):
    await _seed(session)
    session.add(_assignment("bad", start="25:00"))
    await session.commit()

    resp = await client.get("/workforce/api/publications/pub_v2/analytics")

    assert resp.status_code == 500
    assert resp.json()["detail"] == "invalid_shift_time"


async def test_fairness_summary_includes_unassigned_employees(client, session):
    await _seed(session)
    session.add(_assignment("f1"))
    session.add(_assignment("f2", day_offset=1, shift_id="night", start="22:00", end="06:00"))
    await session.commit()

    body = (await client.get("/workforce/api/publications/pub_v2/analytics")).json()
    fairness = body["fairness"]
    rows = {row["employee_id"]: row for row in fairness["by_employee"]}

    assert rows["e1"]["hours"] == 16.0
    assert rows["e1"]["night_shifts"] == 1
    assert rows["e1"]["weekend_shifts"] == 0
    assert rows["e2"]["hours"] == 0.0
    assert fairness["total_hours"] == 16.0
    assert fairness["gini_hours"] == 0.5
    assert fairness["gini_night"] == 0.5
    assert fairness["gini_weekend"] == 0.0


async def test_fairness_reports_zero_for_empty_schedule(client, session):
    await _seed(session)

    body = (await client.get("/workforce/api/publications/pub_v2/analytics")).json()
    fairness = body["fairness"]

    assert fairness["total_hours"] == 0
    assert fairness["gini_hours"] == 0.0
    assert {(row["employee_id"], row["hours"]) for row in fairness["by_employee"]} == {
        ("e1", 0.0),
        ("e2", 0.0),
    }


async def test_analytics_is_read_only(client, session):
    await _seed(session)
    session.add(_assignment("a1"))
    await session.commit()
    before = len((await session.scalars(select(AuditLog))).all())

    await client.get("/workforce/api/publications/pub_v2/analytics")

    after = len((await session.scalars(select(AuditLog))).all())
    assert after == before
