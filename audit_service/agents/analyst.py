"""分析 Agent：按章节并发识别风险，受 audit_concurrency 限制。"""

import asyncio

from audit_service.agents.base import run_json
from audit_service.prompts import ANALYST_PROMPT, SYSTEM_PREFIX
from audit_service.schemas import AnalystOut, Evidence, FindingRecord, Section
from common.llm import LlmClient


def _evidence_block(evidence: list[Evidence]) -> str:
    if not evidence:
        return "（无）"
    return "\n".join(f"- {item.snippet[:120]}" for item in evidence[:5])


def _outline_block(sections: list[Section]) -> str:
    # 每个章节单独送模型，跨章节矛盾（如两条款对病假证明要求相反）原本不可见，附全文概览补齐。
    return "\n".join(f"- {item.heading or '（无标题）'}：{item.text[:160]}" for item in sections)


async def analyze_section(
    llm: LlmClient, *, section: Section, evidence: list[Evidence], outline: str
) -> list[FindingRecord]:
    user = (
        f"章节标题：{section.heading or '（无）'}\n"
        f"章节原文：\n{section.text}\n\n"
        f"可参考依据：\n{_evidence_block(evidence)}\n\n"
        f"全文概览：\n{outline}"
    )
    out = await run_json(llm, system=SYSTEM_PREFIX + ANALYST_PROMPT, user=user, schema=AnalystOut)
    return [
        FindingRecord(
            dimension=item.dimension,
            severity=item.severity,
            quote=item.quote[:1000],
            reason=item.reason[:1000],
            confidence=item.confidence,
            agent="analyst",
            section_order=section.order,
        )
        for item in out.findings
    ]


async def analyze_sections(
    deps, *, sections: list[Section], evidence: list[Evidence], concurrency: int = 2
) -> list[FindingRecord]:
    semaphore = asyncio.Semaphore(max(1, concurrency))
    outline = _outline_block(sections)

    async def one(section: Section) -> list[FindingRecord]:
        async with semaphore:
            return await analyze_section(deps.llm, section=section, evidence=evidence, outline=outline)

    groups = await asyncio.gather(*(one(section) for section in sections))
    # 全文概览会让同一处跨章节矛盾被多个章节各报一次，按维度+摘录去重，避免重复计分与重复核验。
    unique: list[FindingRecord] = []
    seen: set[tuple[str, str]] = set()
    for record in (item for group in groups for item in group):
        key = (record.dimension, record.quote.strip())
        if key in seen:
            continue
        seen.add(key)
        unique.append(record)
    return unique
