"""测试替身：按 schema 名称返回固定 JSON，避免 MockLlm 顺序耦合。"""


class ScriptedLlm:
    def __init__(self, responses: dict[str, dict], *, fail_first: list[Exception] | None = None):
        self.responses = responses
        # 故障注入：按顺序在返回成功结果前抛出，用于覆盖重试与失败路径。
        self.fail_first = list(fail_first or [])
        self.calls: list[dict] = []
        self.last_usage = {"total_tokens": 100}

    async def complete_json(self, *, system: str, user: str, schema, temperature: float = 0.0):
        self.calls.append({"system": system, "user": user})
        if self.fail_first:
            raise self.fail_first.pop(0)
        if schema.__name__ not in self.responses:
            raise AssertionError(f"missing scripted response for {schema.__name__}")
        return schema.model_validate(self.responses[schema.__name__])


class FakeKb:
    def __init__(self, hits: list[dict] | None = None):
        self.hits = hits or []
        self.ingested: list[tuple[str, str, str]] = []

    async def search(self, queries: list[str], *, scope: str, top_k: int = 6) -> list[dict]:
        return [dict(hit, query=queries[0] if queries else "") for hit in self.hits]

    async def ingest(self, name: str, content: str, *, scope: str) -> dict:
        self.ingested.append((name, content, scope))
        return {"name": name, "chunks": 1}
