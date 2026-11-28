import httpx
import pytest
from httpx import ASGITransport

from common.config import get_settings
from common.errors import LlmError
from common.llm import MockLlm
from orchestrator.service import app

TOKEN = {"X-SSA-Service-Token": "test-token"}


class FailingLlm:
    async def complete_json(self, **_kwargs):
        raise LlmError("boom")


@pytest.fixture
async def client(monkeypatch):
    monkeypatch.setattr(get_settings(), "service_token", "test-token")
    original = getattr(app.state, "deps", None)
    app.state.deps = type("Deps", (), {"llm": MockLlm({"say": "好的", "tool_call": None})})()
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.state.deps = original


async def test_requires_service_token(client):
    resp = await client.post("/v1/internal/llm/complete", json={"purpose": "supervisor_turn", "input": {}})
    assert resp.status_code == 401
    assert resp.json()["code"] == "service_token_invalid"


async def test_unknown_purpose_is_422(client):
    resp = await client.post(
        "/v1/internal/llm/complete",
        json={"purpose": "nope", "input": {}},
        headers=TOKEN,
    )
    assert resp.status_code == 422
    assert resp.json()["code"] == "unknown_purpose"


async def test_returns_structured_output_and_version(client):
    resp = await client.post(
        "/v1/internal/llm/complete",
        json={
            "purpose": "supervisor_turn",
            "input": {
                "messages": [{"role": "user", "content": "今天有什么要处理的？"}],
                "tools": [],
                "team_context": {"team_id": "t1", "team_name": "一号店"},
            },
        },
        headers=TOKEN,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["output"]["say"] == "好的"
    assert body["prompt_version"]
    assert body["latency_ms"] >= 0


async def test_llm_failure_is_mapped(client):
    app.state.deps = type("Deps", (), {"llm": FailingLlm()})()
    resp = await client.post(
        "/v1/internal/llm/complete",
        json={"purpose": "supervisor_brief", "input": {"facts": {}}},
        headers=TOKEN,
    )
    assert resp.status_code == 502
    assert resp.json()["code"] == "assistant_upstream_error"


async def test_empty_output_is_502(client):
    app.state.deps = type("Deps", (), {"llm": MockLlm({"say": "", "tool_call": None})})()
    resp = await client.post(
        "/v1/internal/llm/complete",
        json={"purpose": "supervisor_turn", "input": {}},
        headers=TOKEN,
    )
    assert resp.status_code == 502
    assert resp.json()["code"] == "assistant_upstream_error"


async def test_malformed_messages_is_422(client):
    resp = await client.post(
        "/v1/internal/llm/complete",
        json={"purpose": "supervisor_turn", "input": {"messages": [1, 2]}},
        headers=TOKEN,
    )
    assert resp.status_code == 422
    assert resp.json()["code"] == "validation_error"