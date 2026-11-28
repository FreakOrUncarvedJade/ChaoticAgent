from datetime import date

from workforce.assistant.tools import ToolContext, execute_tool
from workforce.auth import Identity
from workforce.models import Employee, Publication, Team, TeamManager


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
