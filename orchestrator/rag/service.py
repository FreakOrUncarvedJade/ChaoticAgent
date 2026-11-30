from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from common.errors import KbNotConfigured, KbUpstreamError, LlmError, SsaError
from common.ids import new_id
from common.models import RagUsageLog, User
from orchestrator.kb_api import call_kb
from orchestrator.llm_runtime import DbLlm
from orchestrator.rag import settings as rag_settings
from orchestrator.rag.quota import (
    daily_limit_for,
    estimate_tokens,
    quota_payload,
    used_tokens_today,
)

NO_MATCH_ANSWER = "制度库中未找到相关条款。"
RAG_TOP_K = 5

SYSTEM_PROMPT = (
    "你是公司制度问答助手。只能依据用户提供的制度条款回答，不得编造或超出条款范围。"
    "若条款不足以回答，answer 直接说明未找到相关条款，citations 返回空数组。"
    "使用简体中文回答。"
    '只输出 JSON：{"answer": "回答内容", "citations": ["引用的文档名"]}。'
)


class RagUnavailable(SsaError):
    code, http_status = "rag_unavailable", 503


class RagDisabled(SsaError):
    code, http_status = "rag_disabled", 403


class RagQuotaExceeded(SsaError):
    code, http_status = "rag_quota_exceeded", 429


class RagAnswer(BaseModel):
    answer: str
    citations: list[str] = Field(default_factory=list)


def build_prompt(question: str, hits: list[dict]) -> str:
    lines = ["以下是制度库检索到的条款："]
    for index, hit in enumerate(hits, 1):
        heading = str(hit.get("heading") or "")
        lines.append(f"[{index}] {hit.get('source', '')} {heading}".strip())
        lines.append(str(hit.get("content") or ""))
    lines.append(f"\n员工问题：{question}")
    return "\n".join(lines)


def _citations(answer: RagAnswer, hits: list[dict]) -> list[str]:
    sources = {str(hit.get("source") or "") for hit in hits}
    picked = [name for name in dict.fromkeys(answer.citations) if name in sources]
    if picked:
        return picked
    first = str(hits[0].get("source") or "") if hits else ""
    return [first] if first else []


def _token_counts(
    usage: dict | None, prompt_text: str, completion_text: str
) -> tuple[int, int, bool]:
    if isinstance(usage, dict):
        prompt_tokens = usage.get("prompt_tokens")
        completion_tokens = usage.get("completion_tokens")
        if isinstance(prompt_tokens, int) and isinstance(completion_tokens, int):
            return prompt_tokens, completion_tokens, False
    prompt_tokens = estimate_tokens(SYSTEM_PROMPT) + estimate_tokens(prompt_text)
    return prompt_tokens, estimate_tokens(completion_text), True


async def _search(question: str) -> list[dict]:
    try:
        payload = await call_kb(
            "POST",
            "/internal/kb/search",
            {"queries": [question], "original_query": question, "top_k": RAG_TOP_K},
            params={"scope": "employee"},
        )
    except (KbNotConfigured, KbUpstreamError) as exc:
        raise RagUnavailable("制度库暂时不可用", details={"cause": exc.code}) from exc
    hits = payload.get("hits") or []
    return [hit for hit in hits if isinstance(hit, dict)]


async def _complete(question: str, hits: list[dict]) -> tuple[RagAnswer, int, int, bool]:
    llm = DbLlm()
    prompt = build_prompt(question, hits)
    try:
        answer = await llm.complete_json(system=SYSTEM_PROMPT, user=prompt, schema=RagAnswer)
    except LlmError as exc:
        raise RagUnavailable("模型未配置或暂时不可用", details={"cause": exc.code}) from exc
    prompt_tokens, completion_tokens, estimated = _token_counts(
        llm.last_usage, prompt, answer.answer
    )
    return answer, prompt_tokens, completion_tokens, estimated


async def ask_question(session: AsyncSession, user: User, question: str) -> dict:
    config = await rag_settings.load_settings(session)
    if not config.enabled:
        raise RagDisabled("员工制度问答未启用")

    daily_limit = await daily_limit_for(session, user.id, config.daily_token_limit)
    used = await used_tokens_today(session, user.id)
    if used >= daily_limit:
        raise RagQuotaExceeded(
            "今日 token 额度已用完",
            details={"daily_limit": daily_limit, "used_today": used},
        )

    hits = await _search(question)
    if not hits:
        # 未命中不调用模型，也不产生 token 消耗。
        return {
            "answer": NO_MATCH_ANSWER,
            "citations": [],
            "tokens": {
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
                "estimated": False,
            },
            "quota": quota_payload(
                enabled=True, daily_limit=daily_limit, used_today=used
            ),
        }

    answer, prompt_tokens, completion_tokens, estimated = await _complete(question, hits)
    citations = _citations(answer, hits)
    session.add(
        RagUsageLog(
            id=new_id("rag_"),
            user_id=user.id,
            username=user.username,
            question=question,
            answer=answer.answer,
            citations=citations,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            estimated=estimated,
        )
    )
    await session.commit()
    total = prompt_tokens + completion_tokens
    return {
        "answer": answer.answer,
        "citations": citations,
        "tokens": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": total,
            "estimated": estimated,
        },
        "quota": quota_payload(
            enabled=True, daily_limit=daily_limit, used_today=used + total
        ),
    }