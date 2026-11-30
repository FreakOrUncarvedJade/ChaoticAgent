import json
import re

from workforce.assistant.tools import TOOL_DEFINITIONS, ToolContext, execute_tool

MAX_LLM_CALLS = 4
MAX_TOOL_CALLS = 8
MAX_HISTORY_MESSAGES = 20
MAX_MESSAGE_CHARS = 2000
MAX_REPLY_CHARS = 2000
MAX_TOOL_BYTES = 8192
# The LLM gateway rejects rendered input above 32000 chars; keep a margin for the
# tool schema and team context so a long history never surfaces as a 502.
MAX_PROMPT_CHARS = 28000
_FALLBACK_REPLY = "请补充更多信息。"
# 模型可能输出 ``[<id>]``，也可能带 ``[chunk_id: <id>]`` 前缀（含中文冒号/空格）。
_CITATION = re.compile(
    r"\[\s*(?:chunk[_ ]?id\s*[:：]\s*)?([0-9a-f]{16})\s*\]", re.IGNORECASE
)


def _hits_from(traces: list[dict]) -> dict[str, dict]:
    hits: dict[str, dict] = {}
    for trace in traces:
        for hit in trace.get("hits") or []:
            hits.setdefault(hit["chunk_id"], hit)
    return hits


def _truncate_bytes(text: str, limit: int) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= limit:
        return text
    return encoded[:limit].decode("utf-8", errors="ignore")


def _fit_messages(messages: list[dict], budget: int) -> list[dict]:
    """Return a copy of ``messages`` whose content fits ``budget`` chars.

    Oldest history entries are dropped first; the last user message is never
    dropped. Only when a message alone exceeds the budget is its content
    truncated, so the caller's message state stays untouched.
    """
    outgoing = [dict(message) for message in messages]
    last_user = max(
        (index for index, message in enumerate(outgoing) if message.get("role") == "user"),
        default=0,
    )

    def total() -> int:
        return sum(len(str(message.get("content") or "")) for message in outgoing)

    while total() > budget and last_user > 0:
        del outgoing[0]
        last_user -= 1
    if total() > budget:
        for index, message in enumerate(outgoing):
            if total() <= budget:
                break
            if index == last_user and len(outgoing) > 1:
                continue
            content = str(message.get("content") or "")
            excess = total() - budget
            message["content"] = content[: max(len(content) - excess, 0)]
    if total() > budget:
        content = str(outgoing[last_user].get("content") or "")
        outgoing[last_user]["content"] = content[:budget]
    return outgoing


async def run_turn(
    messages: list[dict],
    ctx: ToolContext,
    gateway,
    *,
    team_id: str = "",
    team_name: str = "",
) -> dict:
    history = [
        {
            "role": message["role"],
            "content": str(message["content"])[:MAX_MESSAGE_CHARS],
        }
        for message in messages[-MAX_HISTORY_MESSAGES:]
    ]
    team_context = {"team_id": team_id, "team_name": team_name}
    traces: list[dict] = []
    reply = _FALLBACK_REPLY
    last_model = ""
    last_version = ""
    last_latency = 0
    for _ in range(MAX_LLM_CALLS):
        response = await gateway.complete(
            "supervisor_turn",
            {
                "messages": _fit_messages(history, MAX_PROMPT_CHARS),
                "tools": TOOL_DEFINITIONS,
                "team_context": team_context,
            },
        )
        last_model = response.get("model", "")
        last_version = response.get("prompt_version", "")
        last_latency = int(response.get("latency_ms") or 0)
        output = response.get("output") or {}
        tool_call = output.get("tool_call")
        if not tool_call:
            reply = str(output.get("say") or "").strip()[:MAX_REPLY_CHARS] or _FALLBACK_REPLY
            break
        if len(traces) >= MAX_TOOL_CALLS:
            reply = "工具调用次数已达上限，请缩小问题范围。"
            break
        name = tool_call.get("name", "")
        tool_result = await execute_tool(name, tool_call.get("arguments") or {}, ctx)
        # Tools are read-only in this phase; rollback releases the connection before
        # the next gateway call instead of holding the transaction open.
        await ctx.session.rollback()
        traces.append(
            {
                "name": name,
                "ok": tool_result.ok,
                "summary": tool_result.summary,
                "hits": tool_result.data.get("hits") if tool_result.ok else None,
            }
        )
        history.append(
            {
                "role": "tool",
                "name": name,
                "content": _truncate_bytes(
                    json.dumps(tool_result.model_dump(), ensure_ascii=False),
                    MAX_TOOL_BYTES,
                ),
            }
        )
    else:
        reply = "本轮未能完成，请缩小问题范围。"

    hits = _hits_from(traces)
    cited = set(_CITATION.findall(reply))
    citations = [hit for chunk_id, hit in hits.items() if chunk_id in cited]
    return {
        "reply": reply,
        "tool_calls": [
            {key: trace[key] for key in ("name", "ok", "summary")} for trace in traces
        ],
        "citations": citations,
        "citations_valid": cited <= set(hits),
        "model": last_model,
        "prompt_version": last_version,
        "latency_ms": last_latency,
        "degraded": False,
    }
