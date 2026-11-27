import pytest
from cryptography.fernet import Fernet

from common.config import get_settings
from common.errors import LlmError
from common.models import AppSetting
from orchestrator import llm_runtime


@pytest.fixture(autouse=True)
def settings_key(monkeypatch):
    monkeypatch.setenv("SSA_SETTINGS_KEY", Fernet.generate_key().decode())
    get_settings.cache_clear()
    llm_runtime.invalidate_llm_cache()
    yield
    get_settings.cache_clear()
    llm_runtime.invalidate_llm_cache()


async def test_missing_setting_returns_none(session):
    assert await llm_runtime.load_llm_config(session) is None


async def test_stored_config_is_decrypted_and_cached(session):
    from common.security import encrypt_secret

    key = get_settings().settings_key
    session.add(
        AppSetting(
            key=llm_runtime.LLM_SETTING_KEY,
            value={
                "provider": "dashscope",
                "base_url": "https://example.test/v1",
                "model": "qwen-test",
                "api_key_enc": encrypt_secret(key, "sk-secret"),
                "api_key_masked": "sk-s****cret",
            },
        )
    )
    await session.commit()

    config = await llm_runtime.load_llm_config(session)
    assert config is not None
    assert (config.provider, config.model, config.api_key) == ("dashscope", "qwen-test", "sk-secret")

    cached = await llm_runtime.load_llm_config(session)
    assert cached is config


async def test_invalidate_forces_reload(session):
    from common.security import encrypt_secret

    key = get_settings().settings_key
    session.add(
        AppSetting(
            key=llm_runtime.LLM_SETTING_KEY,
            value={"provider": "mock", "base_url": "", "model": "", "api_key_enc": "", "api_key_masked": ""},
        )
    )
    await session.commit()
    assert (await llm_runtime.load_llm_config(session)).provider == "mock"

    row = await session.get(AppSetting, llm_runtime.LLM_SETTING_KEY)
    row.value = {
        "provider": "openai",
        "base_url": "https://example.test/v1",
        "model": "gpt-test",
        "api_key_enc": encrypt_secret(key, "sk-next"),
        "api_key_masked": "sk-n****next",
    }
    await session.commit()
    assert (await llm_runtime.load_llm_config(session)).provider == "mock"

    llm_runtime.invalidate_llm_cache()
    assert (await llm_runtime.load_llm_config(session)).provider == "openai"


async def test_db_llm_fails_loud_when_key_missing(session, monkeypatch):
    session.add(
        AppSetting(
            key=llm_runtime.LLM_SETTING_KEY,
            value={
                "provider": "dashscope",
                "base_url": "https://example.test/v1",
                "model": "qwen-test",
                "api_key_enc": "",
                "api_key_masked": "",
            },
        )
    )
    await session.commit()
    llm_runtime.invalidate_llm_cache()

    async def fake_get_session():
        yield session

    monkeypatch.setattr(llm_runtime, "get_session", fake_get_session)
    client = llm_runtime.DbLlm(get_settings())

    with pytest.raises(LlmError):
        await client._client()
