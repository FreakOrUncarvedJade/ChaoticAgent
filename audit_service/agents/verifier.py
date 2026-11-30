"""校验 Agent：逐条核验分析结论；引用不在原文中视为冲突。"""

import json

from audit_service.agents.base import run_json
from audit_service.prompts import SYSTEM_PREFIX, VERIFIER_PROMPT
from audit_service.schemas import Evidence, FindingRecord, Section, VerifierOut
from common.llm import LlmClient


def _quote_in_text(quote: str, sections: list[Section]) -> bool:
    normalized = "".join(quote.split())
    if not normalized:
        return False
    return any(normalized in "".join(section.text.split()) for section in sections)


async def verify_findings(
    llm: LlmClient, *, findings: list[FindingRecord], sections: list[Section], evidence: list[Evidence]
) -> tuple[list[FindingRecord], str | None]:
    if not findings:
        return [], None
    payload = [
        {"index": index, "dimension": item.dimension, "severity": item.severity, "quote": item.quote, "reason": item.reason}
        for index, item in enumerate(findings)
    ]
    user = "候选风险：\n" + json.dumps(payload, ensure_ascii=False)
    if evidence:
        user += "\n\n依据条款：\n" + "\n".join(f"- {item.snippet[:120]}" for item in evidence[:5])
    out = await run_json(llm, system=SYSTEM_PREFIX + VERIFIER_PROMPT, user=user, schema=VerifierOut)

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