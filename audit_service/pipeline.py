"""六阶段审计编排：读取 → 检索 → 分析 → 校验 → 基线 → 汇总。"""

from dataclasses import dataclass

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from audit_service.agents.analyst import analyze_sections
from audit_service.agents.baseline_agent import run_baseline
from audit_service.agents.reader import read_document
from audit_service.agents.retriever import retrieve
from audit_service.agents.summarizer import summarize
from audit_service.agents.verifier import verify_findings
from audit_service.decision import decide
from audit_service.schemas import BaselineCheck, FindingRecord, SummaryOut
from common.audit_settings import AuditBaseline, AuditBudget, get_budget
from common.audit_status import progress_for
from common.errors import SsaError
from common.ids import new_id
from common.jobs import set_progress
from common.models import DocAudit, DocAuditFinding


class BudgetExceeded(SsaError):
    code, http_status = "audit_budget_exceeded", 409


class AuditConflict(SsaError):
    code, http_status = "audit_conflict", 409


@dataclass
class AuditOutcome:
    status: str
    verdict: str
    risk_score: int
    report: dict


async def _enter(session: AsyncSession, audit: DocAudit, job_id: str, status: str) -> None:
    audit.status = status
    audit.stage = status
    await session.commit()
    await set_progress(session, job_id, progress_for(status))


def _tokens(llm, *, prompt_chars: int) -> int:
    usage = getattr(llm, "last_usage", None)
    if isinstance(usage, dict):
        total = usage.get("total_tokens")
        if isinstance(total, int) and total > 0:
            return total
    return max(1, prompt_chars // 2)


async def _charge(
    session: AsyncSession, audit: DocAudit, deps, *, prompt_chars: int, budget: AuditBudget
) -> None:
    # 只累加本轮实际调用消耗；重试沿用历史 token_usage，避免重复计账或绕过成本上限。
    audit.token_usage += _tokens(deps.llm, prompt_chars=prompt_chars)
    await session.commit()
    if audit.token_usage > budget.doc_token_budget:
        raise BudgetExceeded("审计 token 超出单文档预算")


def _build_report(
    audit: DocAudit,
    *,
    baseline_version: int,
    verdict: str,
    risk_score: int,
    summary: SummaryOut,
    findings: list[FindingRecord],
    checks: list[BaselineCheck],
    evidence,
    queries: list[str],
    facts,
) -> dict:
    return {
        "audit_id": audit.id,
        "doc_name": audit.name,
        "scope": audit.scope,
        "baseline_version": baseline_version,
        "verdict": verdict,
        "risk_score": risk_score,
        "summary": summary.summary,
        "review_hint": summary.review_hint,
        "dimension_scores": summary.dimension_scores,
        "findings": [
            {
                "dimension": item.dimension,
                "severity": item.severity,
                "quote": item.quote,
                "reason": item.reason,
                "verification": item.verified_status,
                "rationale": item.rationale,
            }
            for item in findings
        ],
        "baseline_checks": [item.model_dump() for item in checks],
        "evidence": [
            {"source": item.source, "snippet": item.snippet, "score": item.score} for item in evidence
        ],
        "queries": queries,
        "facts": [item.model_dump() for item in facts],
        "tokens": {"total": audit.token_usage},
        "review_log": [],
    }


async def _persist_findings(
    session: AsyncSession, audit: DocAudit, findings: list[FindingRecord]
) -> None:
    # 重试会重跑全流程，先清空上一次的风险明细，避免重复累积。
    await session.execute(delete(DocAuditFinding).where(DocAuditFinding.audit_id == audit.id))
    for item in findings:
        session.add(
            DocAuditFinding(
                id=new_id("fnd_"),
                audit_id=audit.id,
                dimension=item.dimension,
                severity=item.severity,
                quote=item.quote,
                reason=item.reason,
                confidence=item.confidence,
                agent=item.agent,
                verified_status=item.verified_status,
                rationale=item.rationale,
            )
        )
    await session.commit()


async def run_audit(
    session: AsyncSession,
    audit: DocAudit,
    deps,
    *,
    job_id: str,
    baseline: AuditBaseline,
) -> AuditOutcome:
    text = audit.content
    budget = await get_budget(session)

    await _enter(session, audit, job_id, "reading")
    sections, facts = await read_document(deps.llm, text)
    await _charge(session, audit, deps, prompt_chars=len(text), budget=budget)

    await _enter(session, audit, job_id, "retrieving")
    queries, evidence = await retrieve(deps, sections=sections, facts=facts, scope=audit.scope)
    await _charge(session, audit, deps, prompt_chars=len(text), budget=budget)

    await _enter(session, audit, job_id, "analyzing")
    analyst_findings = await analyze_sections(
        deps,
        sections=sections,
        evidence=evidence,
        concurrency=deps.settings.audit_concurrency,
    )
    await _charge(session, audit, deps, prompt_chars=len(text), budget=budget)

    await _enter(session, audit, job_id, "verifying")
    verified, conflict = await verify_findings(
        deps.llm, findings=analyst_findings, sections=sections, evidence=evidence
    )
    await _charge(session, audit, deps, prompt_chars=len(text), budget=budget)

    await _enter(session, audit, job_id, "baseline")
    doc_class, checks, baseline_findings = await run_baseline(
        deps.llm, text=text, sections=sections, baseline=baseline
    )
    all_findings = [*verified, *baseline_findings]
    await _charge(session, audit, deps, prompt_chars=len(text), budget=budget)

    await _enter(session, audit, job_id, "summarizing")
    decision = decide(
        findings=all_findings, baseline_checks=checks, doc_class=doc_class, baseline=baseline
    )
    summary = await summarize(
        deps.llm,
        doc_name=audit.name,
        verdict=decision.verdict,
        risk_score=decision.risk_score,
        findings=all_findings,
        baseline_checks=checks,
        doc_class=doc_class,
    )
    await _charge(session, audit, deps, prompt_chars=len(text), budget=budget)

    report = _build_report(
        audit,
        baseline_version=baseline.version,
        verdict=decision.verdict,
        risk_score=decision.risk_score,
        summary=summary,
        findings=all_findings,
        checks=checks,
        evidence=evidence,
        queries=queries,
        facts=facts,
    )
    await _persist_findings(session, audit, all_findings)

    if conflict:
        status = "needs_review"
        report["review_hint"] = conflict
    elif decision.needs_review_reason:
        status = "needs_review"
        report["review_hint"] = decision.needs_review_reason
    elif decision.verdict == "allowed":
        status = "allowed"
    else:
        status = "pending_review"

    return AuditOutcome(
        status=status,
        verdict=decision.verdict,
        risk_score=decision.risk_score,
        report=report,
    )