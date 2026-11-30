"""文档审计任务查询、报告/原文下载、基线与预算管理。"""

from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from common.audit_isolation import read_isolated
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
from common.audit_status import progress_for
from common.db import get_session
from common.errors import ConflictError, GoneError, NotFoundError
from common.models import DocAudit, DocAuditFinding, User
from orchestrator.auth import require_admin

router = APIRouter(prefix="/v1/audit", tags=["doc-audit"])
AdminDep = Annotated[User, Depends(require_admin)]
SessionDep = Annotated[AsyncSession, Depends(get_session)]
Scope = Literal["admin", "employee"]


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
