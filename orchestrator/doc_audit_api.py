"""文档审计任务查询、报告/原文下载、基线与预算管理。"""

from datetime import timedelta
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from common.audit_isolation import delete_isolated, read_isolated
from common.audit_report import render_markdown
from common.audit_settings import (
    AuditBaseline,
    AuditBudget,
    get_baseline,
    get_budget,
    save_baseline,
    save_budget,
    today_usage,
)
from common.audit_status import REVIEWABLE_STATUSES, progress_for
from common.config import get_settings
from common.db import get_session
from common.errors import ConflictError, GoneError, NotFoundError
from common.jobs import create_job
from common.models import DocAudit, DocAuditFinding, User, utcnow
from orchestrator.auth import require_admin
from orchestrator.kb_api import _scope_params, call_kb

router = APIRouter(prefix="/v1/audit", tags=["doc-audit"])
AdminDep = Annotated[User, Depends(require_admin)]
SessionDep = Annotated[AsyncSession, Depends(get_session)]
Scope = Literal["admin", "employee"]
_KB_PATH = "/internal/kb/documents"
# 驳回按 spec §6/§12 仅保留结论与风险摘要；review_log 需保留以维持复核留痕。
_REJECT_KEEP_KEYS = (
    "audit_id",
    "doc_name",
    "scope",
    "verdict",
    "risk_score",
    "summary",
    "review_hint",
    "tokens",
    "review_log",
)


class ReviewIn(BaseModel):
    action: Literal["allow", "reject", "archive"]
    # 与 doc_audit.review_comment 列宽 String(1000) 对齐，超长在入口即拒绝。
    comment: str = Field(default="", max_length=1000)


def _task_out(audit: DocAudit) -> dict:
    report = audit.report_json or {}
    return {
        "audit_id": audit.id,
        "name": audit.name,
        "scope": audit.scope,
        "status": audit.status,
        "stage": audit.stage,
        "progress": progress_for(audit.status, audit.stage),
        "verdict": audit.verdict,
        "risk_score": audit.risk_score,
        "budget_exceeded": audit.budget_exceeded,
        "summary": report.get("summary", ""),
        "review_hint": report.get("review_hint", ""),
        "token_usage": audit.token_usage,
        "reviewed_by": audit.reviewed_by,
        "review_action": audit.review_action,
        "created_at": audit.created_at.isoformat(),
        "finished_at": audit.finished_at.isoformat() if audit.finished_at else None,
    }


def _finding_out(item: DocAuditFinding) -> dict:
    return {
        "dimension": item.dimension,
        "severity": item.severity,
        "quote": item.quote,
        "reason": item.reason,
        "confidence": item.confidence,
        "agent": item.agent,
        "verified_status": item.verified_status,
        "rationale": item.rationale,
    }


async def _load(session: AsyncSession, audit_id: str) -> DocAudit:
    audit = await session.get(DocAudit, audit_id)
    if audit is None:
        raise NotFoundError("审计任务不存在")
    return audit


async def _load_for_update(session: AsyncSession, audit_id: str) -> DocAudit:
    """复核/重试读取审计行时加行锁，锁持有到 commit，串行化并发操作。

    SQLite 会忽略 FOR UPDATE（测试环境），PostgreSQL 下才真正互斥；
    未命中记录仍返回 None 由调用方转 404，锁语义不改变 404/409 判定。
    """
    audit = await session.get(DocAudit, audit_id, with_for_update=True)
    if audit is None:
        raise NotFoundError("审计任务不存在")
    return audit


@router.get("/tasks")
async def list_tasks(
    _admin: AdminDep,
    session: SessionDep,
    scope: Scope | None = None,
    status: str | None = None,
    limit: int = Query(50, ge=1, le=200),
) -> dict:
    stmt = select(DocAudit)
    count_stmt = select(func.count()).select_from(DocAudit)
    if scope:
        stmt = stmt.where(DocAudit.scope == scope)
        count_stmt = count_stmt.where(DocAudit.scope == scope)
    if status:
        stmt = stmt.where(DocAudit.status == status)
        count_stmt = count_stmt.where(DocAudit.status == status)
    total = int(await session.scalar(count_stmt) or 0)
    rows = (await session.scalars(stmt.order_by(DocAudit.created_at.desc()).limit(limit))).all()
    return {"items": [_task_out(row) for row in rows], "total": total}


@router.get("/tasks/{audit_id}")
async def get_task(audit_id: str, _admin: AdminDep, session: SessionDep) -> dict:
    audit = await _load(session, audit_id)
    report = audit.report_json or {}
    findings = (
        await session.scalars(
            select(DocAuditFinding)
            .where(DocAuditFinding.audit_id == audit.id)
            .order_by(DocAuditFinding.created_at)
        )
    ).all()
    detail = _task_out(audit)
    detail.update(
        {
            "baseline_version": report.get("baseline_version"),
            "dimension_scores": report.get("dimension_scores", {}),
            "baseline_checks": report.get("baseline_checks", []),
            "evidence": report.get("evidence", []),
            "queries": report.get("queries", []),
            "review_comment": audit.review_comment,
            "reviewed_at": audit.reviewed_at.isoformat() if audit.reviewed_at else None,
            "review_log": report.get("review_log", []),
            "findings": [_finding_out(item) for item in findings],
        }
    )
    return detail


@router.get("/tasks/{audit_id}/report")
async def get_report(
    audit_id: str,
    _admin: AdminDep,
    session: SessionDep,
    # 对外参数名固定为 format（spec §10.1），内部变量避免遮蔽内建 format。
    fmt: Literal["md", "json"] = Query("json", alias="format"),
):
    audit = await _load(session, audit_id)
    if not audit.report_json:
        raise ConflictError("审计报告尚未生成")
    if fmt == "md":
        text = render_markdown(audit.report_json)
        filename = quote(f"{audit.name}-audit.md", safe="")
        return Response(
            text,
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
        )
    return audit.report_json


@router.get("/tasks/{audit_id}/source")
async def get_source(audit_id: str, _admin: AdminDep, session: SessionDep) -> dict:
    audit = await _load(session, audit_id)
    # 隔离区路径拼接只接受系统生成的 audit_id；read_isolated 内部再校验一次白名单。
    content = audit.content or read_isolated(audit.id)
    if not content:
        raise GoneError("原文已清理")
    return {"audit_id": audit.id, "name": audit.name, "content": content}


@router.get("/baseline")
async def read_baseline(_admin: AdminDep, session: SessionDep) -> dict:
    return (await get_baseline(session)).model_dump()


@router.put("/baseline")
async def write_baseline(body: AuditBaseline, _admin: AdminDep, session: SessionDep) -> dict:
    return (await save_baseline(session, body)).model_dump()


@router.get("/budget")
async def read_budget(_admin: AdminDep, session: SessionDep) -> dict:
    budget = await get_budget(session)
    return {
        "used_today": await today_usage(session),
        "doc_token_budget": budget.doc_token_budget,
        "daily_token_budget": budget.daily_token_budget,
    }


@router.put("/budget")
async def write_budget(body: AuditBudget, _admin: AdminDep, session: SessionDep) -> dict:
    budget = await save_budget(session, body)
    return {
        "used_today": await today_usage(session),
        "doc_token_budget": budget.doc_token_budget,
        "daily_token_budget": budget.daily_token_budget,
    }


def _log_review(audit: DocAudit, action: str, comment: str, admin: str) -> None:
    """复核留痕追加到 report_json.review_log，保留历史记录不覆盖。"""
    report = dict(audit.report_json or {})
    log = list(report.get("review_log", []))
    log.append(
        {
            "action": action,
            "comment": comment,
            "by": admin,
            "at": utcnow().isoformat(),
        }
    )
    report["review_log"] = log
    audit.report_json = report


def _prune_report_for_reject(audit: DocAudit) -> None:
    """驳回后删除完整报告，仅保留结论与风险摘要（spec §6/§12）。"""
    report = audit.report_json or {}
    audit.report_json = {key: report[key] for key in _REJECT_KEEP_KEYS if key in report}


@router.post("/tasks/{audit_id}/review")
async def review_task(
    audit_id: str,
    body: ReviewIn,
    admin: AdminDep,
    session: SessionDep,
) -> dict:
    audit = await _load_for_update(session, audit_id)
    if audit.status not in REVIEWABLE_STATUSES:
        raise ConflictError("当前状态不可复核", details={"status": audit.status})

    if body.action == "allow":
        # 先入库，成功后才落状态；kb 失败保持原状态，便于原样重试。
        await call_kb(
            "POST",
            _KB_PATH,
            {"name": audit.name, "content": audit.content},
            params=_scope_params(audit.scope),
        )
        audit.status = "ingested"
        audit.verdict = "allowed"
        audit.stage = "ingesting"
        audit.isolated_path = None
        delete_isolated(audit.id)
    elif body.action == "reject":
        # 驳回只保留结论与风险摘要，不保留原文与逐字摘录（含证件号等隐私）。
        audit.status = "rejected_final"
        audit.verdict = "rejected"
        audit.content = ""
        audit.isolated_path = None
        _prune_report_for_reject(audit)
        await session.execute(delete(DocAuditFinding).where(DocAuditFinding.audit_id == audit.id))
        delete_isolated(audit.id)
    else:
        audit.status = "archived"
        audit.verdict = audit.verdict or "unrelated"
        audit.isolated_path = None
        delete_isolated(audit.id)

    audit.reviewed_by = admin.username
    audit.review_action = body.action
    audit.review_comment = body.comment
    audit.reviewed_at = utcnow()
    audit.finished_at = utcnow()
    _log_review(audit, body.action, body.comment, admin.username)
    await session.commit()
    return _task_out(audit)


@router.post("/tasks/{audit_id}/retry")
async def retry_task(audit_id: str, _admin: AdminDep, session: SessionDep) -> dict:
    audit = await _load_for_update(session, audit_id)
    if audit.status != "failed":
        raise ConflictError("仅失败任务可重试", details={"status": audit.status})

    audit.status = "pending"
    audit.stage = "pending"
    audit.verdict = None
    audit.risk_score = 0
    audit.budget_exceeded = False
    audit.report_json = None
    audit.isolated_path = None
    audit.finished_at = None
    delete_isolated(audit.id)
    # token_usage 保留：当日与单文档预算按实际消耗累计，避免重试绕过成本上限。
    await create_job(
        session,
        kind="doc_audit",
        payload={"audit_id": audit.id},
        deadline_at=utcnow() + timedelta(seconds=get_settings().audit_deadline_s),
    )
    await session.commit()
    return _task_out(audit)
