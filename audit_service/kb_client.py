"""kb_service 内部接口客户端；仅后端带服务令牌调用。"""

import httpx

from common.config import get_settings
from common.errors import KbNotConfigured, KbUpstreamError

_HEADER = "X-SSA-Service-Token"


def _scope_params(scope: str) -> dict:
    return {} if scope == "admin" else {"scope": scope}


class KbClient:
    async def _post(self, path: str, body: dict, *, params: dict | None = None) -> dict:
        settings = get_settings()
        if not settings.kb_url or not settings.service_token:
            raise KbNotConfigured("知识库未配置")
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.post(
                    f"{settings.kb_url.rstrip('/')}{path}",
                    json=body,
                    headers={_HEADER: settings.service_token},
                    params=params,
                )
        except httpx.HTTPError as exc:
            raise KbUpstreamError("知识库暂时不可用", details={"cause": type(exc).__name__}) from exc
        if resp.status_code >= 400:
            raise KbUpstreamError("知识库暂时不可用", details={"status": resp.status_code})
        try:
            return resp.json()
        except ValueError as exc:
            raise KbUpstreamError("知识库暂时不可用", details={"cause": "invalid_json"}) from exc

    async def _search_once(self, queries: list[str], *, scope: str, top_k: int) -> list[dict]:
        body = {"queries": queries, "original_query": queries[0], "top_k": top_k}
        data = await self._post("/internal/kb/search", body, params=_scope_params(scope))
        return [
            {
                "source": hit.get("source", ""),
                "snippet": hit.get("content", ""),
                "score": float(hit.get("score", 0.0)),
                "query": queries[0],
            }
            for hit in data.get("hits", [])
        ]

    async def search(self, queries: list[str], *, scope: str, top_k: int = 6) -> list[dict]:
        """employee 同时查管理端与员工库，管理端结果作为权威依据。"""
        if not queries:
            return []
        # kb_service SearchIn 限制最多 3 条检索式，客户端先兜底截断。
        queries = queries[:3]
        hits = await self._search_once(queries, scope="admin", top_k=top_k)
        if scope != "admin":
            hits += await self._search_once(queries, scope=scope, top_k=top_k)
        seen: set[tuple[str, str]] = set()
        unique = []
        for hit in sorted(hits, key=lambda item: item["score"], reverse=True):
            key = (hit["source"], hit["snippet"])
            if key in seen:
                continue
            seen.add(key)
            unique.append(hit)
        return unique[:8]

    async def ingest(self, name: str, content: str, *, scope: str) -> dict:
        return await self._post(
            "/internal/kb/documents", {"name": name, "content": content}, params=_scope_params(scope)
        )