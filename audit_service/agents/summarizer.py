"""汇总 Agent：只写摘要、维度分与复核建议；判定由 decision.py 负责。"""

import json

from audit_service.agents.base import run_json
from audit_service.prompts import SUMMARIZER_PROMPT, SYSTEM_PREFIX
from audit_service.schemas import BaselineCheck, FindingRecord, SummaryOut
from common.errors import LlmError
from common.llm import LlmClient


async def summarize(
    llm: LlmClient,
    *,
    doc_name: str,
    verdict: str,
    risk_score: int,
    findings: list[FindingRecord],
    baseline_checks: list[BaselineCheck],
    doc_class: str,
    needs_review: bool = False,
) -> SummaryOut:
    facts = {
        "doc_name": doc_name,
        "verdict": verdict,
        "risk_score": risk_score,
        "doc_class": doc_class,
        "needs_review": needs_review,
        "findings": [
            {
                "dimension": item.dimension,
                "severity": item.severity,
                "reason": item.reason,
                "verification": item.verified_status,
            }
            for item in findings
        ],
        "baseline_failures": [item.rule_id for item in baseline_checks if not item.passed],
        "baseline_passed": [item.rule_id for item in baseline_checks if item.passed],
    }
    out = await run_json(
        llm,
        system=SYSTEM_PREFIX + SUMMARIZER_PROMPT,
        user=json.dumps(facts, ensure_ascii=False),
        schema=SummaryOut,
    )
    if not out.summary.strip():
        raise LlmError("汇总 Agent 返回空摘要")
    scores = {key: max(0, min(100, int(value))) for key, value in out.dimension_scores.items()}
    return SummaryOut(
        summary=out.summary.strip()[:600],
        dimension_scores=scores,
        review_hint=out.review_hint.strip()[:300],
    )
