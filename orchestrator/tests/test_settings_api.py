import httpx
import pytest
from cryptography.fernet import Fernet
from httpx import ASGITransport

from common.config import get_settings
from common.db import get_session as db_dep
from common.errors import LlmError
from common.ids import new_id
from common.models import AppSetting, User
from common.security import hash_password
from orchestrator import auth, llm_runtime, settings_api
from orchestrator.service import app

PASSWORD = "secret-pass"
API_KEY = "sk-1234567890abcdef"


@pytest.fixture(autouse=True)
def isolated_settings(monkeypatch):
    monkeypatch.setenv("SSA_SETTINGS_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("SSA_LLM_PROVIDER", "mock")
    monkeypatch.setenv("SSA_LLM_API_KEY", "")
    get_settings.cache_clear()
    llm_runtime.invalidate_llm_cache()
    yield
    get_settings.cache_clear()
    llm_runtime.invalidate_llm_cache()


@pytest.fixture
async def client(session):
    user = User(id=new_id("usr_"), username="admin", password_hash=hash_password(PASSWORD))
    session.add(user)
    await session.commit()

    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    auth.reset_login_rate_limit()
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        assert (
            await c.post("/v1/auth/login", json={"username": "admin", "password": PASSWORD})
        ).status_code == 204
        yield c
    app.dependency_overrides.clear()
    auth.reset_login_rate_limit()


async def test_settings_require_auth(session):
    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        assert (await c.get("/v1/settings/llm")).status_code == 401
    app.dependency_overrides.clear()


async def test_get_defaults_when_nothing_saved(client):
    body = (await client.get("/v1/settings/llm")).json()
    assert body["provider"] == "mock"
    assert body["api_key_masked"] == ""
    assert body["updated_at"] is None


async def test_put_masks_key_and_never_returns_plaintext(client, session):
    resp = await client.put(
        "/v1/settings/llm",
        json={
            "provider": "dashscope",
            "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "model": "qwen-test",
            "api_key": API_KEY,
        },
    )
    assert resp.status_code == 200
    assert resp.json()["api_key_masked"] == "sk-1****cdef"
    assert API_KEY not in resp.text

    row = await session.get(AppSetting, llm_runtime.LLM_SETTING_KEY)
    assert API_KEY not in str(row.value)
    assert row.value["api_key_enc"]

    assert API_KEY not in (await client.get("/v1/settings/llm")).text


async def test_put_without_key_preserves_stored_key(client, session):
    payload = {
        "provider": "dashscope",
        "base_url": "https://example.test/v1",
        "model": "qwen-test",
    }
    assert (await client.put("/v1/settings/llm", json={**payload, "api_key": API_KEY})).status_code == 200
    resp = await client.put("/v1/settings/llm", json={**payload, "model": "qwen-next"})
    assert resp.status_code == 200
    assert resp.json()["api_key_masked"] == "sk-1****cdef"

    llm_runtime.invalidate_llm_cache()
    cfg = await llm_runtime.load_llm_config(session)
    assert cfg is not None and cfg.api_key == API_KEY and cfg.model == "qwen-next"


async def test_save_fails_loud_without_settings_key(client, monkeypatch):
    monkeypatch.setenv("SSA_SETTINGS_KEY", "")
    get_settings.cache_clear()
    resp = await client.put(
        "/v1/settings/llm",
        json={"provider": "dashscope", "base_url": "https://x.test/v1", "model": "m", "api_key": API_KEY},
    )
    assert resp.status_code == 500
    assert resp.json()["code"] == "configuration_error"


async def test_save_rejects_real_provider_without_key(client):
    resp = await client.put(
        "/v1/settings/llm",
        json={"provider": "dashscope", "base_url": "https://x.test/v1", "model": "m"},
    )
    assert resp.status_code == 422


async def test_mock_test_endpoint_is_ok(client):
    resp = await client.post("/v1/settings/llm/test")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["model"] == "mock"


async def test_test_endpoint_reports_upstream_error(client, monkeypatch):
    assert (
        await client.put(
            "/v1/settings/llm",
            json={
                "provider": "dashscope",
                "base_url": "https://example.test/v1",
                "model": "qwen-test",
                "api_key": API_KEY,
            },
        )
    ).status_code == 200

    async def failing_probe(config, timeout_s):
        raise LlmError("上游鉴权失败")

    monkeypatch.setattr(settings_api, "_probe", failing_probe)
    body = (await client.post("/v1/settings/llm/test")).json()
    assert body["ok"] is False
    assert body["message"] == "上游鉴权失败"
