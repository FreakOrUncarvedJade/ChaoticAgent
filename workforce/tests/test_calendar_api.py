from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy import select

from workforce import calendar_api
from workforce.auth import Identity, get_identity
from workforce.db import get_session as db_dep
from workforce.main import app
from workforce.models import Assignment, CalendarToken, Employee, Publication, Team, TeamManager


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
    session.add(Employee(id="e1", user_id="u1", team_id="t1", employee_no="E1", display_name="张三"))
    session.add(TeamManager(team_id="t1", user_id="u_mgr"))
    await session.commit()


async def test_employee_calendar_url_is_created_once(client, session, as_identity):
    await _seed(session)
    as_identity(Identity("u1", "E1", False))
    first = await client.get("/workforce/api/me/calendar")
    second = await client.get("/workforce/api/me/calendar")
    assert first.status_code == 200
    assert first.json()["url"].startswith("/workforce-api/calendar/")
    assert first.json()["url"] == second.json()["url"]
    assert len((await session.scalars(select(CalendarToken))).all()) == 1


async def test_concurrent_first_subscription_reuses_existing_token(
    client, session, as_identity, monkeypatch
):
    await _seed(session)
    session.add(CalendarToken(employee_id="e1", token="tok_existing"))
    await session.commit()
    as_identity(Identity("u1", "E1", False))
    real_find = calendar_api._find_token
    calls = {"count": 0}

    async def flaky_find(sess, employee_id):
        calls["count"] += 1
        if calls["count"] == 1:
            return None
        return await real_find(sess, employee_id)

    monkeypatch.setattr(calendar_api, "_find_token", flaky_find)
    resp = await client.get("/workforce/api/me/calendar")
    assert resp.status_code == 200
    assert resp.json()["url"] == "/workforce-api/calendar/tok_existing.ics"
    assert calls["count"] == 2
    assert len((await session.scalars(select(CalendarToken))).all()) == 1


async def test_calendar_requires_employee(client, session, as_identity):
    await _seed(session)
    as_identity(Identity("u_mgr", "mgr", False))
    assert (await client.get("/workforce/api/me/calendar")).status_code == 404


async def test_reset_invalidates_old_token(client, session, as_identity):
    await _seed(session)
    as_identity(Identity("u1", "E1", False))
    old = (await client.get("/workforce/api/me/calendar")).json()["url"]
    old_token = old.rsplit("/", 1)[-1].removesuffix(".ics")
    as_identity(Identity("u_mgr", "mgr", False))
    reset = await client.post("/workforce/api/employees/e1/calendar-token/reset")
    assert reset.status_code == 200
    assert reset.json()["url"] != old
    row = await session.get(CalendarToken, "e1")
    assert row.token != old_token


async def test_reset_other_team_is_404(client, session, as_identity):
    await _seed(session)
    as_identity(Identity("u_other", "other", False))
    assert (
        await client.post("/workforce/api/employees/e1/calendar-token/reset")
    ).status_code == 404


def _app_path(url: str) -> str:
    # _url() returns the browser/proxy prefix; the ASGI app serves /workforce/api.
    return url.replace("/workforce-api", "/workforce/api")


def _team_today(timezone: str) -> date:
    return datetime.now(UTC).astimezone(ZoneInfo(timezone)).date()


def _team_timezone_case() -> tuple[str, date, date]:
    # Pick a timezone whose local date differs from the UTC date right now.
    # Etc/GMT+12 is UTC-12 (local date one day behind); Pacific/Kiritimati is
    # UTC+14 (local date one day ahead). The Etc sign follows POSIX naming.
    now = datetime.now(UTC)
    timezone = "Etc/GMT+12" if now.hour < 12 else "Pacific/Kiritimati"
    return timezone, now.date(), now.astimezone(ZoneInfo(timezone)).date()


async def _seed_schedule(session, *, timezone: str = "Asia/Shanghai") -> date:
    start = _team_today(timezone) + timedelta(days=1)
    session.add(Publication(id="pub_v1", team_id="t1", session_id="s1", version=1,
                            period_start=start, days=3, status="superseded",
                            result_hash="h1"))
    session.add(Publication(id="pub_v2", team_id="t1", session_id="s2", version=2,
                            period_start=start, days=3, status="published",
                            result_hash="h2"))
    session.add(Employee(id="e2", team_id="t1", employee_no="E2", display_name="李四"))
    session.add(Assignment(id="a1", publication_id="pub_v1", employee_id="e1",
                           date=start, shift_id="old", start_time="08:00", end_time="16:00"))
    session.add(Assignment(id="a2", publication_id="pub_v2", employee_id="e1",
                           date=start, shift_id="morning", start_time="08:00", end_time="16:00"))
    session.add(Assignment(id="a3", publication_id="pub_v2", employee_id="e2",
                           date=start, shift_id="afternoon", start_time="12:00", end_time="20:00"))
    await session.commit()
    return start


async def test_feed_returns_only_own_latest_published(client, session, as_identity):
    await _seed(session)
    start = await _seed_schedule(session)
    as_identity(Identity("u1", "E1", False))
    url = (await client.get("/workforce/api/me/calendar")).json()["url"]
    assert url.startswith("/workforce-api/calendar/")
    resp = await client.get(_app_path(url))
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/calendar")
    assert resp.headers["cache-control"] == "no-cache"
    assert "SUMMARY:班次 morning" in resp.text
    assert "SUMMARY:班次 old" not in resp.text
    assert "SUMMARY:班次 afternoon" not in resp.text
    assert resp.text.count("BEGIN:VEVENT") == 1
    assert f"e2-{start.isoformat()}" not in resp.text


async def test_feed_merges_upcoming_published_periods(client, session, as_identity):
    await _seed(session)
    today = _team_today("Asia/Shanghai")
    first_start = today + timedelta(days=1)
    second_start = today + timedelta(days=8)
    session.add(Publication(id="pub_next", team_id="t1", session_id="s_next", version=1,
                            period_start=first_start, days=3, status="published",
                            result_hash="h_next"))
    session.add(Publication(id="pub_later", team_id="t1", session_id="s_later", version=1,
                            period_start=second_start, days=2, status="published",
                            result_hash="h_later"))
    session.add(Assignment(id="a_next", publication_id="pub_next", employee_id="e1",
                           date=first_start, shift_id="morning", start_time="08:00", end_time="16:00"))
    session.add(Assignment(id="a_later", publication_id="pub_later", employee_id="e1",
                           date=second_start, shift_id="evening", start_time="16:00", end_time="00:00"))
    await session.commit()
    as_identity(Identity("u1", "E1", False))
    url = (await client.get("/workforce/api/me/calendar")).json()["url"]
    resp = await client.get(_app_path(url))
    assert resp.status_code == 200
    assert resp.text.count("BEGIN:VEVENT") == 2
    assert f"UID:e1-{first_start.isoformat()}@ssa-workforce" in resp.text
    assert f"UID:e1-{second_start.isoformat()}@ssa-workforce" in resp.text
    assert "SUMMARY:班次 morning" in resp.text
    assert "SUMMARY:班次 evening" in resp.text


async def test_feed_overlapping_periods_keep_newest_publication(client, session, as_identity):
    await _seed(session)
    day = _team_today("Asia/Shanghai") + timedelta(days=2)
    now = datetime.now(UTC)
    session.add(Publication(id="pub_prev", team_id="t1", session_id="s_prev", version=1,
                            period_start=day, days=1, status="published",
                            result_hash="h_prev", published_at=now - timedelta(hours=2)))
    session.add(Publication(id="pub_new", team_id="t1", session_id="s_new", version=2,
                            period_start=day, days=1, status="published",
                            result_hash="h_new", published_at=now - timedelta(hours=1)))
    session.add(Assignment(id="a_prev", publication_id="pub_prev", employee_id="e1",
                           date=day, shift_id="morning", start_time="08:00", end_time="16:00"))
    session.add(Assignment(id="a_new", publication_id="pub_new", employee_id="e1",
                           date=day, shift_id="evening", start_time="16:00", end_time="00:00"))
    await session.commit()
    as_identity(Identity("u1", "E1", False))
    url = (await client.get("/workforce/api/me/calendar")).json()["url"]
    resp = await client.get(_app_path(url))
    assert resp.status_code == 200
    assert resp.text.count("BEGIN:VEVENT") == 1
    assert resp.text.count(f"UID:e1-{day.isoformat()}@ssa-workforce") == 1
    assert "SUMMARY:班次 evening" in resp.text
    assert "SUMMARY:班次 morning" not in resp.text


async def test_feed_ignores_ended_periods(client, session, as_identity):
    await _seed(session)
    today = _team_today("Asia/Shanghai")
    ended_start = today - timedelta(days=10)
    upcoming_start = today + timedelta(days=3)
    now = datetime.now(UTC)
    session.add(Publication(id="pub_ended", team_id="t1", session_id="s_ended", version=1,
                            period_start=ended_start, days=2, status="published",
                            result_hash="h_ended", published_at=now))
    session.add(Publication(id="pub_upcoming", team_id="t1", session_id="s_upcoming",
                            version=1, period_start=upcoming_start, days=2,
                            status="published", result_hash="h_upcoming",
                            published_at=now - timedelta(hours=1)))
    session.add(Assignment(id="a_ended", publication_id="pub_ended", employee_id="e1",
                           date=ended_start, shift_id="old", start_time="08:00", end_time="16:00"))
    session.add(Assignment(id="a_upcoming", publication_id="pub_upcoming", employee_id="e1",
                           date=upcoming_start, shift_id="fresh", start_time="08:00", end_time="16:00"))
    await session.commit()
    as_identity(Identity("u1", "E1", False))
    url = (await client.get("/workforce/api/me/calendar")).json()["url"]
    resp = await client.get(_app_path(url))
    assert resp.status_code == 200
    assert resp.text.count("BEGIN:VEVENT") == 1
    assert "SUMMARY:班次 fresh" in resp.text
    assert "SUMMARY:班次 old" not in resp.text


async def test_feed_filters_by_team_timezone_today(client, session, as_identity):
    await _seed(session)
    timezone, utc_today, local_today = _team_timezone_case()
    assert local_today != utc_today
    team = await session.get(Team, "t1")
    team.timezone = timezone
    # The edge period ends on team-local today; the other one ended exactly on
    # team-local yesterday. A UTC-date filter gets one of them wrong in either
    # branch: when local = UTC-1 the edge period is dropped; when local = UTC+1
    # the ended period is kept.
    session.add(Publication(id="pub_ends_today", team_id="t1", session_id="s_edge",
                            version=1, period_start=local_today - timedelta(days=1),
                            days=2, status="published", result_hash="h_edge"))
    session.add(Publication(id="pub_ended", team_id="t1", session_id="s_done",
                            version=1, period_start=local_today - timedelta(days=2),
                            days=2, status="published", result_hash="h_done"))
    session.add(Assignment(id="a_edge", publication_id="pub_ends_today", employee_id="e1",
                           date=local_today - timedelta(days=1), shift_id="edge",
                           start_time="08:00", end_time="16:00"))
    session.add(Assignment(id="a_done", publication_id="pub_ended", employee_id="e1",
                           date=local_today - timedelta(days=2), shift_id="done",
                           start_time="08:00", end_time="16:00"))
    await session.commit()
    as_identity(Identity("u1", "E1", False))
    url = (await client.get("/workforce/api/me/calendar")).json()["url"]
    resp = await client.get(_app_path(url))
    assert resp.status_code == 200
    assert resp.text.count("BEGIN:VEVENT") == 1
    assert "SUMMARY:班次 edge" in resp.text
    assert "SUMMARY:班次 done" not in resp.text
    assert (
        f"UID:e1-{(local_today - timedelta(days=1)).isoformat()}@ssa-workforce"
        in resp.text
    )


async def test_feed_invalid_token_is_404(client):
    assert (await client.get("/workforce/api/calendar/not-a-real-token.ics")).status_code == 404


async def test_feed_old_token_after_reset_is_404(client, session, as_identity):
    await _seed(session)
    await _seed_schedule(session)
    as_identity(Identity("u1", "E1", False))
    old_url = (await client.get("/workforce/api/me/calendar")).json()["url"]
    as_identity(Identity("u_mgr", "mgr", False))
    new_url = (
        await client.post("/workforce/api/employees/e1/calendar-token/reset")
    ).json()["url"]
    assert (await client.get(_app_path(old_url))).status_code == 404
    assert (await client.get(_app_path(new_url))).status_code == 200


async def test_feed_without_publication_is_empty_calendar(client, session, as_identity):
    await _seed(session)
    as_identity(Identity("u1", "E1", False))
    url = (await client.get("/workforce/api/me/calendar")).json()["url"]
    resp = await client.get(_app_path(url))
    assert resp.status_code == 200
    assert "BEGIN:VCALENDAR" in resp.text
    assert "BEGIN:VEVENT" not in resp.text


async def test_feed_invalid_timezone_is_500(client, session, as_identity):
    await _seed(session)
    await _seed_schedule(session)
    team = await session.get(Team, "t1")
    team.timezone = "Bad/Zone"
    await session.commit()
    as_identity(Identity("u1", "E1", False))
    url = (await client.get("/workforce/api/me/calendar")).json()["url"]
    assert (await client.get(_app_path(url))).status_code == 500
