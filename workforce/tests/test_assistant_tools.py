from datetime import UTC, date, datetime, timedelta

from workforce.assistant.tools import ToolContext, execute_tool
from workforce.auth import Identity
from workforce.models import Assignment, Employee, Publication, Team, TeamManager


async def _seed(session):
    session.add(Team(id="t1", name="A店"))
    session.add(TeamManager(team_id="t1", user_id="u1"))
    session.add(Employee(id="e1", user_id="u9", team_id="t1", employee_no="E1", display_name="张三"))
    session.add(
        Publication(id="p1", team_id="t1", session_id="s1", version=1,
                    period_start=date(2026, 11, 24), days=7, payload={}, result_hash="h")
    )
    await session.commit()


async def test_unknown_tool_is_rejected(session):
    await _seed(session)
    ctx = ToolContext(session=session, identity=Identity("u1", "E1", False), kb=None)
    result = await execute_tool("drop_table", {}, ctx)
    assert result.ok is False
    assert result.error == "unknown_tool"


async def test_team_members_returns_roster(session):
    await _seed(session)
    ctx = ToolContext(session=session, identity=Identity("u1", "E1", False), kb=None)
    result = await execute_tool("team_members", {"team_id": "t1"}, ctx)
    assert result.ok is True
    assert result.data["items"][0]["display_name"] == "张三"


async def test_unmanaged_team_is_rejected(session):
    await _seed(session)
    session.add(Team(id="t2", name="B店"))
    await session.commit()
    ctx = ToolContext(session=session, identity=Identity("u1", "E1", False), kb=None)
    result = await execute_tool("team_members", {"team_id": "t2"}, ctx)
    assert result.ok is False
    assert result.error == "not_found"


async def test_search_sop_without_kb_reports_not_configured(session):
    ctx = ToolContext(session=session, identity=Identity("u1", "E1", False), kb=None)
    result = await execute_tool("search_sop", {"queries": ["客诉"]}, ctx)
    assert result.ok is False
    assert result.error == "kb_not_configured"


async def test_publication_diff_counts_before_truncating(session):
    session.add(Team(id="t1", name="A店"))
    session.add(TeamManager(team_id="t1", user_id="u1"))
    session.add(
        Publication(id="p1", team_id="t1", session_id="s1", version=1,
                    period_start=date(2026, 11, 17), days=7, payload={}, result_hash="h1",
                    published_at=datetime(2026, 11, 17, tzinfo=UTC))
    )
    session.add(
        Publication(id="p2", team_id="t1", session_id="s1", version=2,
                    period_start=date(2026, 11, 24), days=7, payload={}, result_hash="h2",
                    published_at=datetime(2026, 11, 24, tzinfo=UTC))
    )
    for index in range(60):
        session.add(
            Assignment(
                id=f"a{index:02d}",
                publication_id="p2",
                employee_id="e1",
                date=date(2026, 11, 24) + timedelta(days=index),
                shift_id="morning",
                start_time="09:00",
                end_time="17:00",
            )
        )
    await session.commit()
    ctx = ToolContext(session=session, identity=Identity("u1", "E1", False), kb=None)
    result = await execute_tool("publication_diff", {"team_id": "t1"}, ctx)
    assert result.ok is True
    assert result.data["total_added"] == 60
    assert result.data["total_removed"] == 0
    assert result.data["truncated"] is True
    assert len(result.data["added"]) == 50
    assert "60" in result.summary


async def test_open_gaps_invalid_shift_time_becomes_tool_error(session):
    session.add(Team(id="t1", name="A店"))
    session.add(TeamManager(team_id="t1", user_id="u1"))
    session.add(
        Employee(id="e1", user_id="u9", team_id="t1", employee_no="E1", display_name="张三")
    )
    session.add(
        Publication(id="p1", team_id="t1", session_id="s1", version=1,
                    period_start=date(2026, 11, 23), days=7, payload={}, result_hash="h")
    )
    session.add(
        Assignment(id="a_bad", publication_id="p1", employee_id="e1",
                   date=date(2026, 11, 24), shift_id="morning",
                   start_time="25:00", end_time="09:00")
    )
    await session.commit()
    ctx = ToolContext(session=session, identity=Identity("u1", "E1", False), kb=None)
    result = await execute_tool("open_gaps", {"team_id": "t1"}, ctx)
    assert result.ok is False
    assert result.error == "invalid_data"


async def test_publication_diff_without_publications_says_none_published(session):
    session.add(Team(id="t1", name="A店"))
    session.add(TeamManager(team_id="t1", user_id="u1"))
    await session.commit()
    ctx = ToolContext(session=session, identity=Identity("u1", "E1", False), kb=None)
    result = await execute_tool("publication_diff", {"team_id": "t1"}, ctx)
    assert result.ok is True
    assert result.data["current"] is None
    assert result.data["previous"] is None
    assert result.data["added"] == []
    assert result.data["removed"] == []
    assert result.data["total_added"] == 0
    assert result.data["total_removed"] == 0
    assert result.data["truncated"] is False
    assert result.summary == "尚无已发布班表"
