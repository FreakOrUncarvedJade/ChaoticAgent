import httpx
import pytest
from httpx import ASGITransport

from common.db import get_session as db_dep
from common.ids import new_id
from common.llm import MockLlm
from common.models import User
from common.security import hash_password
from orchestrator import auth
from orchestrator.assistant_api import reset_assistant_rate_limit
from orchestrator.service import app

PASSWORD = "secret-pass"


@pytest.fixture
async def client(session):
    user = User(id=new_id("usr_"), username="admin", password_hash=hash_password(PASSWORD))
    session.add(user)
    await session.commit()

    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    original_deps = getattr(app.state, "deps", None)
    app.state.deps = type(
        "Deps",
        (),
        {
            "llm": MockLlm(
                {
                    "reply": "请补充班次",
                    "questions": [{"id": "shifts", "prompt": "几班？", "options": ["两班"]}],
                    "draft": None,
                    "assumptions": [],
                }
            )
        },
    )()
    auth.reset_login_rate_limit()
    reset_assistant_rate_limit()
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        assert (
            await c.post("/v1/auth/login", json={"username": "admin", "password": PASSWORD})
        ).status_code == 204
        yield c
    app.dependency_overrides.clear()
    app.state.deps = original_deps
    reset_assistant_rate_limit()


async def test_assistant_requires_auth(session):
    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        resp = await c.post(
            "/v1/templates/assistant/next", json={"messages": [{"role": "user", "content": "排班"}]}
        )
        assert resp.status_code == 401
    app.dependency_overrides.clear()


async def test_assistant_returns_questions(client):
    resp = await client.post(
        "/v1/templates/assistant/next",
        json={"messages": [{"role": "user", "content": "帮我给咖啡店排班"}], "draft": None},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["reply"] == "请补充班次"
    assert body["questions"][0]["id"] == "shifts"
    assert body["ready"] is False


async def test_assistant_rejects_oversized_draft(client):
    payload = {
        "messages": [{"role": "user", "content": "排班"}],
        "draft": {"big": "x" * 70000},
    }
    resp = await client.post("/v1/templates/assistant/next", json=payload)
    # common.errors.ValidationError.http_status == 422（项目统一语义），不改错误码。
    assert resp.status_code == 422
    assert resp.json()["code"] == "validation_error"


async def test_assistant_rate_limits_per_user(client):
    payload = {"messages": [{"role": "user", "content": "排班"}], "draft": None}
    for _ in range(30):
        assert (await client.post("/v1/templates/assistant/next", json=payload)).status_code == 200
    resp = await client.post("/v1/templates/assistant/next", json=payload)
    assert resp.status_code == 429
