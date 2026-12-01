"""六阶段审计编排：读取 → 检索 → 分析 → 校验 → 基线 → 汇总。"""

import asyncio
from dataclasses import dataclass, field
from types import SimpleNamespace

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from audit_service.agents.analyst import analyze_sections
from audit_service.agents.baseline_agent import run_baseline
from audit_service.agents.reader import read_document
from audit_service.agents.retriever import retrieve
from audit_service.agents.summarizer import summarize
from audit_service.agents.verifier import verify_findings
from audit_service.decision import decide
from audit_service.prompts import PROMPT_VERSION
from audit_service.schemas import BaselineCheck, FindingRecord, SummaryOut
from common.audit_settings import AuditBaseline, AuditBudget, get_budget
from common.audit_status import progress_for
from common.errors import SsaError
from common.ids import new_id
from common.jobs import set_progress
from common.llm import cached_prompt_tokens
from common.models import DocAudit, DocAuditFinding, utcnow
from common.redaction import redact_text


class BudgetExceeded(SsaError):
    code, http_status = "audit_budget_exceeded", 409


@dataclass
class AuditOutcome:
    status: str
    verdict: str
    risk_score: int
    report: dict


@dataclass
class _TokenMeter:
    """按每次模型调用累计 token；一个阶段可能并发调用多次，必须在调用处记账。"""

    llm: object
    stage_tokens: int = 0
    # 本轮命中的前缀缓存 token，用于观测 Prompt Cache 效果（不抵扣预算）。
    cached_tokens: int = 0
    # 模型客户端的 last_usage 是共享状态，并发调用会互相覆盖用量；
    # 因此在锁内串行完成「调用 + 读用量 + 记账」，保证 token 统计与预算判定准确。
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False, compare=False)

    async def complete_json(self, *, system: str, user: str, schema, temperature: float = 0.0):
        async with self._lock:
            out = await self.llm.complete_json(
                system=system, user=user, schema=schema, temperature=temperature
            )
            self.stage_tokens += self._usage(user)
            self.cached_tokens += cached_prompt_tokens(getattr(self.llm, "last_usage", None))
            return out

    def _usage(self, prompt: str) -> int:
        usage = getattr(self.llm, "last_usage", None)
        if isinstance(usage, dict):
            total = usage.get("total_tokens")
            if isinstance(total, int) and total > 0:
                return total
        return max(1, len(prompt) // 2)

    def take(self) -> int:
        tokens, self.stage_tokens = self.stage_tokens, 0
        return tokens

    @property
    def model_name(self) -> str:
        return str(getattr(self.llm, "model", "") or "mock")


@dataclass
class _StageClock:
    items: list[dict] = field(default_factory=list)

    def start(self, stage: str) -> None:
        now = utcnow().isoformat()
        if self.items:
            self.items[-1]["finished_at"] = now
        self.items.append({"stage": stage, "started_at": now, "finished_at": ""})

    def close(self) -> None:
        if self.items:
            self.items[-1]["finished_at"] = utcnow().isoformat()

    def as_list(self) -> list[dict]:
        return [dict(item) for item in self.items]


async def _enter(
    session: AsyncSession, audit: DocAudit, job_id: str, clock: _StageClock, status: str
) -> None:
    clock.start(status)
    audit.status = status
    audit.stage = status
    await session.commit()
    await set_progress(session, job_id, progress_for(status))


async def _charge(
    session: AsyncSession, audit: DocAudit, meter: _TokenMeter, budget: AuditBudget
) -> None:
    # 只累加本轮实际调用消耗；重试沿用历史 token_usage，避免重复计账或绕过成本上限。
    audit.token_usage += meter.take()
    await session.commit()
    if audit.token_usage > budget.doc_token_budget:
        raise BudgetExceeded("审计 token 超出单文档预算")


def _build_report(
    audit: DocAudit,
    *,
    baseline_version: int,
    doc_class: str,
    verdict: str,
    risk_score: int,
    summary: SummaryOut,
    findings: list[FindingRecord],
    checks: list[BaselineCheck],
    evidence,
    queries: list[str],
    facts,
    stages: list[dict],
    llm_model: str,
    cached_tokens: int = 0,
) -> dict:
    return {
        "audit_id": audit.id,
        # 报告可追溯：记录本次使用的模型与提示词版本，便于复现与回归对比。
        "llm_model": llm_model,
        "prompt_version": PROMPT_VERSION,
        "doc_name": audit.name,
        "scope": audit.scope,
        "verdict": verdict,
        "risk_score": risk_score,
        "summary": summary.summary,
        "baseline_version": baseline_version,
        "doc_class": doc_class,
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
        "review_hint": summary.review_hint,
        "tokens": audit.token_usage,
        "tokens_cached": cached_tokens,
        "stages": stages,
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
    # 入模前脱敏：所有 Agent 只看脱敏文本；确定性敏感检测仍在基线 Agent 用原文完成。
    text = redact_text(audit.content, [item.regex for item in baseline.sensitive_patterns])
    budget = await get_budget(session)
    meter = _TokenMeter(deps.llm)
    # 所有 Agent 都经由计数代理调用模型，多章节并发调用的用量同样被计入。
    deps = SimpleNamespace(llm=meter, kb=deps.kb, settings=deps.settings)
    clock = _StageClock()

    await _enter(session, audit, job_id, clock, "reading")
    sections, facts = await read_document(deps.llm, text)
    await _charge(session, audit, meter, budget)

    await _enter(session, audit, job_id, clock, "retrieving")
    queries, evidence = await retrieve(deps, sections=sections, facts=facts, scope=audit.scope)
    await _charge(session, audit, meter, budget)

    await _enter(session, audit, job_id, clock, "analyzing")
    analyst_findings = await analyze_sections(
        deps,
        sections=sections,
        evidence=evidence,
        concurrency=deps.settings.audit_concurrency,
    )
    await _charge(session, audit, meter, budget)

    await _enter(session, audit, job_id, clock, "verifying")
    verified, conflict = await verify_findings(
        deps.llm, findings=analyst_findings, sections=sections, evidence=evidence
    )
    await _charge(session, audit, meter, budget)

    await _enter(session, audit, job_id, clock, "baseline")
    doc_class, checks, baseline_findings = await run_baseline(
        deps.llm, text=audit.content, sections=sections, baseline=baseline
    )
    all_findings = [*verified, *baseline_findings]
    await _charge(session, audit, meter, budget)

    await _enter(session, audit, job_id, clock, "summarizing")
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
        needs_review=bool(conflict or decision.needs_review_reason),
    )
    await _charge(session, audit, meter, budget)
    clock.close()

    report = _build_report(
        audit,
        baseline_version=baseline.version,
        doc_class=doc_class,
        verdict=decision.verdict,
        risk_score=decision.risk_score,
        summary=summary,
        findings=all_findings,
        checks=checks,
        evidence=evidence,
        queries=queries,
        facts=facts,
        stages=clock.as_list(),
        llm_model=meter.model_name,
        cached_tokens=meter.cached_tokens,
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
