from datetime import date

import httpx
import pytest
from httpx import ASGITransport

from common.errors import AssistantUpstreamError
from workforce.assistant import api as assistant_api
from workforce.auth import Identity, get_identity
from workforce.db import get_session as db_dep
from workforce.main import app
from workforce.models import Confirmation, Employee, Publication, Team, TeamManager


class FakeGateway:
    async def complete(self, purpose, data):
        if purpose == "supervisor_brief":
            output = {
                "title": "今日简报",
                "summary": "无待处理",
                "highlights": [],
                "risks": [],
                "actions": [],
                "citation_ids": [],
            }
        elif purpose == "supervisor_handover":
            output = {
                "summary": "正常交接",
                "key_events": [],
                "pending_items": [],
                "next_shift_notes": [],
                "checklist": [],
            }
        else:
            output = {"title": "请确认班表", "body": "请尽快确认。"}
        return {"output": output, "model": "mock", "prompt_version": "v1", "latency_ms": 1}


class FailingGateway:
    async def complete(self, purpose, data):
        raise AssistantUpstreamError("AI 助手暂时不可用")


class CitingGateway(FakeGateway):
    def __init__(self, citation_ids):
        self.citation_ids = list(citation_ids)

    async def complete(self, purpose, data):
        payload = await super().complete(purpose, data)
        payload["output"]["citation_ids"] = list(self.citation_ids)
        return payload


@pytest.fixture
async def client(session, monkeypatch):
    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    app.dependency_overrides[get_identity] = lambda: Identity("u1", "E1", False)
    monkeypatch.setattr(assistant_api, "build_gateway", lambda: FakeGateway())
    monkeypatch.setattr(assistant_api, "build_kb", lambda: None)
    assistant_api.reset_rate_limit()
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


async def _seed(session):
    session.add(Team(id="t1", name="A店"))
    session.add(TeamManager(team_id="t1", user_id="u1"))
    await session.commit()


async def test_brief_returns_facts_and_narrative(client, session, monkeypatch):
    await _seed(session)
    resp = await client.post(
        "/workforce/api/assistant/brief", json={"team_id": "t1", "date": "2026-11-28"}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["narrative"]["title"] == "今日简报"
    assert body["facts"]["pending"] == []
    assert body["facts"]["publication_id"] is None
    assert body["degraded"] is False

    monkeypatch.setattr(assistant_api, "build_gateway", lambda: FailingGateway())
    degraded = await client.post(
        "/workforce/api/assistant/brief", json={"team_id": "t1", "date": "2026-11-28"}
    )
    assert degraded.status_code == 200
    payload = degraded.json()
    assert payload["degraded"] is True
    assert payload["narrative"]["title"] == "2026-11-28 今日简报"


async def test_brief_facts_only_contain_the_requested_team(client, session):
    session.add(Team(id="t1", name="A店"))
    session.add(Team(id="t2", name="B店"))
    session.add(TeamManager(team_id="t1", user_id="u1"))
    session.add(TeamManager(team_id="t2", user_id="u1"))
    await session.commit()

    resp = await client.post(
        "/workforce/api/assistant/brief", json={"team_id": "t1", "date": "2026-11-28"}
    )
    assert resp.status_code == 200
    teams = [item["team_id"] for item in resp.json()["facts"]["ops"]["items"]]
    assert teams == ["t1"]


async def test_handover_draft_returns_sections(client, session):
    await _seed(session)
    resp = await client.post(
        "/workforce/api/assistant/handover/draft",
        json={"team_id": "t1", "date": "2026-11-28", "shift_id": "late", "free_text": "设备正常"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["content"]["summary"] == "正常交接"
    assert "citation_ids" not in body["content"]
    assert body["citations_valid"] is True
    assert body["degraded"] is False


async def test_handover_strips_unvalidated_citations(client, session, monkeypatch):
    await _seed(session)
    monkeypatch.setattr(
        assistant_api, "build_gateway", lambda: CitingGateway(["deadbeefdeadbeef"])
    )
    resp = await client.post(
        "/workforce/api/assistant/handover/draft",
        json={"team_id": "t1", "date": "2026-11-28", "free_text": "设备正常"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert "citation_ids" not in body["content"]
    assert body["citations_valid"] is False


async def test_brief_drops_unvalidated_citations(client, session, monkeypatch):
    await _seed(session)
    monkeypatch.setattr(
        assistant_api, "build_gateway", lambda: CitingGateway(["deadbeefdeadbeef"])
    )
    resp = await client.post(
        "/workforce/api/assistant/brief", json={"team_id": "t1", "date": "2026-11-28"}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["narrative"]["citation_ids"] == []
    assert body["citations_valid"] is False

    monkeypatch.setattr(assistant_api, "build_gateway", lambda: CitingGateway([]))
    clean = await client.post(
        "/workforce/api/assistant/brief", json={"team_id": "t1", "date": "2026-11-28"}
    )
    assert clean.status_code == 200
    assert clean.json()["citations_valid"] is True
    assert clean.json()["narrative"]["citation_ids"] == []


async def test_scene_endpoints_are_rate_limited(client, session, monkeypatch):
    await _seed(session)
    monkeypatch.setattr(assistant_api, "_LIMIT", 1)
    calls = [
        ("/workforce/api/assistant/brief", {"team_id": "t1", "date": "2026-11-28"}),
        (
            "/workforce/api/assistant/handover/draft",
            {"team_id": "t1", "date": "2026-11-28", "free_text": "设备正常"},
        ),
        ("/workforce/api/assistant/notice/draft", {"team_id": "t1"}),
    ]
    for path, payload in calls:
        assistant_api.reset_rate_limit()
        first = await client.post(path, json=payload)
        assert first.status_code == 200
        limited = await client.post(path, json=payload)
        assert limited.status_code == 429
        assert limited.json()["detail"] == "assistant_rate_limited"


async def test_notice_draft_lists_recipients(client, session, monkeypatch):
    await _seed(session)
    session.add(Team(id="t2", name="B店"))
    session.add(
        Publication(
            id="p1",
            team_id="t1",
            session_id="s1",
            version=1,
            period_start=date(2026, 11, 24),
            days=7,
            payload={},
            result_hash="h1",
        )
    )
    session.add(
        Employee(id="e1", user_id="u9", team_id="t1", employee_no="E1", display_name="张三")
    )
    session.add(Confirmation(publication_id="p1", employee_id="e1", status="pending"))
    await session.commit()

    resp = await client.post("/workforce/api/assistant/notice/draft", json={"team_id": "t1"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["title"] == "请确认班表"
    assert body["recipients"] == [{"employee_id": "e1", "display_name": "张三"}]
    assert "citation_ids" not in body
    assert body["citations_valid"] is True
    assert body["degraded"] is False

    denied = await client.post("/workforce/api/assistant/notice/draft", json={"team_id": "t2"})
    assert denied.status_code == 404
    assert "B店" not in denied.text

    monkeypatch.setattr(assistant_api, "build_gateway", lambda: FailingGateway())
    fallback = await client.post("/workforce/api/assistant/notice/draft", json={"team_id": "t1"})
    assert fallback.status_code == 200
    assert fallback.json()["degraded"] is True
    assert fallback.json()["body"] == "请尽快确认本期班表。"
