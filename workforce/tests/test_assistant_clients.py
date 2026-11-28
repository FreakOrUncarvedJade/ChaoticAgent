import httpx
import pytest
import respx

from common.errors import AssistantUpstreamError
from workforce.assistant.clients import KbClient, KbNotConfigured, LlmGateway


@respx.mock
async def test_gateway_returns_full_response():
    respx.post("http://orchestrator/v1/internal/llm/complete").mock(
        return_value=httpx.Response(
            200, json={"output": {"say": "好的"}, "model": "mock", "prompt_version": "v1"}
        )
    )
    gateway = LlmGateway("http://orchestrator", "token")
    body = await gateway.complete("supervisor_turn", {})
    assert body["output"] == {"say": "好的"}
    assert body["prompt_version"] == "v1"


@respx.mock
async def test_gateway_maps_upstream_error():
    respx.post("http://orchestrator/v1/internal/llm/complete").mock(
        return_value=httpx.Response(502, json={"code": "assistant_upstream_error"})
    )
    gateway = LlmGateway("http://orchestrator", "token")
    with pytest.raises(AssistantUpstreamError):
        await gateway.complete("supervisor_turn", {})


async def test_kb_without_url_fails_loud():
    client = KbClient("", "token")
    with pytest.raises(KbNotConfigured):
        await client.search(["客诉"], original_query="客诉")


@respx.mock
async def test_kb_returns_hits():
    respx.post("http://kb/internal/kb/search").mock(
        return_value=httpx.Response(200, json={"hits": [], "corpus_version": "x"})
    )
    client = KbClient("http://kb", "token")
    assert (await client.search(["客诉"], original_query="客诉"))["corpus_version"] == "x"
