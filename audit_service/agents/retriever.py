"""检索 Agent：模型只生成检索式，实际召回由平台调用知识库完成。"""

from audit_service.agents.base import run_json
from audit_service.prompts import RETRIEVER_PROMPT, SYSTEM_PREFIX
from audit_service.schemas import Evidence, Fact, RetrieverOut, Section

FALLBACK_QUERY = "公司制度 适用范围"


def _digest(sections: list[Section], facts: list[Fact]) -> str:
    parts = [f"章节标题：{s.heading or '（无）'}\n{s.text[:200]}" for s in sections[:3]]
    if facts:
        parts.append("关键事实：" + "；".join(f"{f.name}={f.value}" for f in facts[:8]))
    return "\n\n".join(parts)[:2000] or "（空文档）"


async def retrieve(deps, *, sections: list[Section], facts: list[Fact], scope: str) -> tuple[list[str], list[Evidence]]:
    out = await run_json(
        deps.llm,
        system=SYSTEM_PREFIX + RETRIEVER_PROMPT,
        user=_digest(sections, facts),
        schema=RetrieverOut,
    )
    queries = [item.strip() for item in out.queries if item.strip()][:3] or [FALLBACK_QUERY]
    hits = await deps.kb.search(queries, scope=scope)
    return queries, [Evidence.model_validate(hit) for hit in hits]