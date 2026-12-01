import json

import httpx
import pytest
from pydantic import BaseModel

from common.errors import LlmError, LlmParseError
from common.llm import MockLlm, OpenAiLlm, cached_prompt_tokens


class Draft(BaseModel):
    note: str


def _client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_cached_prompt_tokens_reads_provider_fields():
    # DeepSeek 用顶层 prompt_cache_hit_tokens，OpenAI 用 prompt_tokens_details.cached_tokens。
    assert cached_prompt_tokens({"prompt_cache_hit_tokens": 128}) == 128
    assert cached_prompt_tokens({"prompt_tokens_details": {"cached_tokens": 64}}) == 64
    # 缺失字段、非法值与未命中（0）统一按 0 处理。
    assert cached_prompt_tokens(None) == 0
    assert cached_prompt_tokens({}) == 0
    assert cached_prompt_tokens({"prompt_cache_hit_tokens": 0}) == 0
    assert cached_prompt_tokens({"prompt_tokens_details": {"cached_tokens": "60"}}) == 0


async def test_mock_llm_returns_scripted_schema():
    llm = MockLlm([{"note": "第一条"}, {"note": "第二条"}])
    assert (await llm.complete_json(system="s", user="u", schema=Draft)).note == "第一条"
    assert (await llm.complete_json(system="s", user="u", schema=Draft)).note == "第二条"
    assert len(llm.calls) == 2


async def test_mock_llm_repeats_last_response():
    llm = MockLlm({"note": "唯一"})
    assert (await llm.complete_json(system="s", user="u", schema=Draft)).note == "唯一"
    assert (await llm.complete_json(system="s", user="u", schema=Draft)).note == "唯一"


async def test_openai_llm_parses_json_body():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/chat/completions")
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": '{"note": "来自模型"}'}}]},
        )

    llm = OpenAiLlm(
        base_url="https://example.test/v1",
        api_key="k",
        model="m",
        timeout_s=5,
        client=_client(handler),
    )
    assert (await llm.complete_json(system="s", user="u", schema=Draft)).note == "来自模型"


async def test_openai_llm_bad_json_raises_parse_error(monkeypatch):
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": "not json"}}]})

    async def fake_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr("common.llm.asyncio.sleep", fake_sleep)
    llm = OpenAiLlm(
        base_url="https://example.test/v1",
        api_key="k",
        model="m",
        timeout_s=5,
        client=_client(handler),
    )
    with pytest.raises(LlmParseError):
        await llm.complete_json(system="s", user="u", schema=Draft)


async def test_openai_llm_null_content_raises_parse_error(monkeypatch):
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": None}}]})

    async def fake_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr("common.llm.asyncio.sleep", fake_sleep)
    llm = OpenAiLlm(
        base_url="https://example.test/v1",
        api_key="k",
        model="m",
        timeout_s=5,
        client=_client(handler),
    )
    with pytest.raises(LlmParseError):
        await llm.complete_json(system="s", user="u", schema=Draft)


async def test_openai_llm_client_error_not_retried(monkeypatch):
    calls = {"count": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        return httpx.Response(400, json={"error": "bad request"})

    async def fake_sleep(_delay: float) -> None:
        raise AssertionError("4xx 不应重试")

    monkeypatch.setattr("common.llm.asyncio.sleep", fake_sleep)
    llm = OpenAiLlm(
        base_url="https://example.test/v1",
        api_key="k",
        model="m",
        timeout_s=5,
        client=_client(handler),
    )
    with pytest.raises(LlmError):
        await llm.complete_json(system="s", user="u", schema=Draft)
    assert calls["count"] == 1


async def test_dashscope_provider_disables_thinking():
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"note": "ok"}'}}]})

    llm = OpenAiLlm(
        base_url="https://example.test/v1",
        api_key="k",
        model="m",
        timeout_s=5,
        provider="dashscope",
        client=_client(handler),
    )
    await llm.complete_json(system="s", user="u", schema=Draft)
    assert bodies[0]["enable_thinking"] is False
    assert "stream" not in bodies[0]

    other = OpenAiLlm(
        base_url="https://example.test/v1",
        api_key="k",
        model="m",
        timeout_s=5,
        provider="openai",
        client=_client(handler),
    )
    await other.complete_json(system="s", user="u", schema=Draft)
    assert "enable_thinking" not in bodies[1]


async def test_openai_llm_retries_server_errors(monkeypatch):
    calls = {"count": 0}
    sleeps: list[float] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        if calls["count"] == 1:
            return httpx.Response(500, json={"error": "upstream"})
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"note": "重试成功"}'}}]})

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    monkeypatch.setattr("common.llm.asyncio.sleep", fake_sleep)
    llm = OpenAiLlm(
        base_url="https://example.test/v1",
        api_key="k",
        model="m",
        timeout_s=5,
        client=_client(handler),
    )
    assert (await llm.complete_json(system="s", user="u", schema=Draft)).note == "重试成功"
    assert calls["count"] == 2
    assert sleeps == [0.2]
