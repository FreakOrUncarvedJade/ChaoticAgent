"""校验 Agent：逐条核验分析结论；引用不在原文中视为冲突。"""

import json

from audit_service.agents.base import run_json
from audit_service.prompts import SYSTEM_PREFIX, VERIFIER_PROMPT
from audit_service.schemas import Evidence, FindingRecord, Section, VerifierOut
from common.llm import LlmClient


def _normalize(text: str) -> str:
    return "".join(text.split())


def _quote_in_text(quote: str, sections: list[Section]) -> bool:
    """按章节单独比对，避免把相邻章节拼接后产生跨章节边界的伪匹配。"""
    normalized = _normalize(quote)
    if not normalized:
        return False
    return any(normalized in _normalize(section.text) for section in sections)


async def verify_findings(
    llm: LlmClient, *, findings: list[FindingRecord], sections: list[Section], evidence: list[Evidence]
) -> tuple[list[FindingRecord], str | None]:
    # 空入参直接返回同一个列表，与下方「原地修改并返回」的语义保持一致。
    if not findings:
        return findings, None
    payload = [
        {"index": index, "dimension": item.dimension, "severity": item.severity, "quote": item.quote, "reason": item.reason}
        for index, item in enumerate(findings)
    ]
    user = "候选风险：\n" + json.dumps(payload, ensure_ascii=False)
    if evidence:
        user += "\n\n依据条款：\n" + "\n".join(f"- {item.snippet[:120]}" for item in evidence[:5])
    out = await run_json(llm, system=SYSTEM_PREFIX + VERIFIER_PROMPT, user=user, schema=VerifierOut)

    # 只按候选风险的序号回填；模型返回的越界或重复序号不会影响结果。
    by_index = {item.finding_index: item for item in out.results}
    conflict: str | None = None
    for index, finding in enumerate(findings):
        result = by_index.get(index)
        if result is None:
            finding.verified_status = "uncertain"
            finding.rationale = "校验 Agent 未返回该项"
            continue
        if (
            result.verified_status == "confirmed"
            # 敏感维度豁免原文定位：ANALYST_PROMPT 要求敏感摘录只输出脱敏形式，
            # 严格子串匹配必然失败，会让敏感项永远无法 confirmed。真正敏感值的
            # 确定性确认由基线 Agent 的敏感正则负责，LLM 的敏感项只是补充。
            and finding.dimension != "sensitive"
            and not _quote_in_text(finding.quote, sections)
        ):
            finding.verified_status = "uncertain"
            finding.rationale = "摘录未在原文中定位"
            conflict = "分析结论与原文不一致，需人工复核"
            continue
        finding.verified_status = result.verified_status
        finding.rationale = result.rationale[:200]
    return findings, conflict
