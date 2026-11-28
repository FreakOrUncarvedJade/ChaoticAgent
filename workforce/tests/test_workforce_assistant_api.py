import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy import select

from workforce.assistant import api as assistant_api
from workforce.auth import Identity, get_identity
from workforce.db import get_session as db_dep
from workforce.main import app
from workforce.models import AuditLog, Team, TeamManager


class FakeGateway:
    async def complete(self, purpose, data):
        return {
            "output": {"say": "今天没有待处理事项。", "tool_call": None},
            "model": "mock",
            "prompt_version": "v1",
            "latency_ms": 1,
        }


class RecordingGateway(FakeGateway):
    def __init__(self, session):
        self.session = session
        self.in_transactions: list[bool] = []
        self.data = []

    async def complete(self, purpose, data):
        self.in_transactions.append(self.session.in_transaction())
        self.data.append(data)
        return await super().complete(purpose, data)


@pytest.fixture
def gateway(session):
    return RecordingGateway(session)


@pytest.fixture
async def client(session, gateway, monkeypatch):
    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    app.dependency_overrides[get_identity] = lambda: Identity("u1", "E1", False)
    monkeypatch.setattr(assistant_api, "build_gateway", lambda: gateway)
    monkeypatch.setattr(assistant_api, "build_kb", lambda: None)
    assistant_api.reset_rate_limit()
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


async def _seed(session):
    session.add(Team(id="t1", name="A店"))
    session.add(TeamManager(team_id="t1", user_id="u1"))
    await session.commit()


async def test_chat_returns_reply_and_audit(client, session, gateway):
    await _seed(session)
    resp = await client.post(
        "/workforce/api/assistant/chat",
        json={"messages": [{"role": "user", "content": "今天有什么要处理的？"}], "team_id": "t1"},
    )
    assert resp.status_code == 200
    assert resp.json()["reply"]
    assert gateway.data[0]["team_context"] == {"team_id": "t1", "team_name": "A店"}
    audits = (await session.scalars(select(AuditLog))).all()
    rows = [row for row in audits if row.action == "assistant.turn"]
    assert len(rows) == 1
    row = rows[0]
    assert row.entity == "team"
    assert row.entity_id == "t1"
    assert row.detail == {
        "purpose": "supervisor_turn",
        "tools": [],
        "model": "mock",
        "prompt_version": "v1",
        "latency_ms": 1,
        "citations": [],
        "citations_valid": True,
    }
    assert "今天有什么要处理的？" not in str(row.detail)


async def test_chat_releases_transaction_during_llm_calls(client, session, gateway):
    await _seed(session)
    resp = await client.post(
        "/workforce/api/assistant/chat",
        json={"messages": [{"role": "user", "content": "今天有什么要处理的？"}], "team_id": "t1"},
    )
    assert resp.status_code == 200
    assert gateway.in_transactions
    assert all(open_tx is False for open_tx in gateway.in_transactions)


async def test_chat_rejects_unmanaged_team(client, session):
    session.add(Team(id="t2", name="B店"))
    await session.commit()
    resp = await client.post(
        "/workforce/api/assistant/chat",
        json={"messages": [{"role": "user", "content": "hi"}], "team_id": "t2"},
    )
    assert resp.status_code == 404
    assert resp.json()["detail"] == "not_found"
    assert "B店" not in resp.text
