"""测试替身：按 schema 名称返回固定 JSON，避免 MockLlm 顺序耦合。"""


class ScriptedLlm:
    def __init__(self, responses: dict[str, dict]):
        self.responses = responses
        self.calls: list[dict] = []
        self.last_usage = {"total_tokens": 100}

    async def complete_json(self, *, system: str, user: str, schema, temperature: int = 0):
        self.calls.append({"system": system, "user": user})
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
