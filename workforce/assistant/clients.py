import httpx

from common.errors import AssistantUpstreamError, KbNotConfigured, KbUpstreamError

_HEADER = "X-SSA-Service-Token"


class LlmGateway:
    def __init__(self, base_url: str, token: str, timeout_s: float = 45.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout_s = timeout_s

    async def complete(self, purpose: str, data: dict) -> dict:
        try:
            async with httpx.AsyncClient(timeout=self.timeout_s) as client:
                resp = await client.post(
                    f"{self.base_url}/v1/internal/llm/complete",
                    json={"purpose": purpose, "input": data},
                    headers={_HEADER: self.token},
                )
        except httpx.HTTPError as exc:
            raise AssistantUpstreamError(
                "AI 助手暂时不可用", details={"cause": type(exc).__name__}
            ) from exc
        if resp.status_code >= 400:
            raise AssistantUpstreamError(
                "AI 助手暂时不可用", details={"status": resp.status_code}
            )
        return resp.json()


class KbClient:
    def __init__(self, base_url: str, token: str, timeout_s: float = 30.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout_s = timeout_s

    async def search(self, queries: list[str], *, original_query: str, top_k: int = 5) -> dict:
        if not self.base_url:
            raise KbNotConfigured("知识库未配置")
        try:
            async with httpx.AsyncClient(timeout=self.timeout_s) as client:
                resp = await client.post(
                    f"{self.base_url}/internal/kb/search",
                    json={"queries": queries, "original_query": original_query, "top_k": top_k},
                    headers={_HEADER: self.token},
                )
        except httpx.HTTPError as exc:
            raise KbUpstreamError("知识库暂时不可用", details={"cause": type(exc).__name__}) from exc
        if resp.status_code >= 400:
            raise KbUpstreamError("知识库暂时不可用", details={"status": resp.status_code})
        return resp.json()
