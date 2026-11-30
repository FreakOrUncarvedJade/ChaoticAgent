from dataclasses import dataclass
from typing import Annotated

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from common.errors import KbNotConfigured, KbUpstreamError
from workforce import gaps_api
from workforce.auth import Identity
from workforce.models import (
    Assignment,
    Confirmation,
    Employee,
    LeaveRequest,
    Publication,
    SwapRequest,
    Team,
    TeamManager,
)

_TEAM_PARAMETERS = {
    "type": "object",
    "properties": {"team_id": {"type": "string"}},
    "required": ["team_id"],
}

TOOL_DEFINITIONS = [
    {
        "name": "ops_summary",
        "description": "团队运营摘要",
        "parameters": {"type": "object", "properties": {}},
    },
    {"name": "team_schedule", "description": "当前发布班表", "parameters": _TEAM_PARAMETERS},
    {"name": "team_members", "description": "团队成员", "parameters": _TEAM_PARAMETERS},
    {"name": "pending_approvals", "description": "待审批请假与换班", "parameters": _TEAM_PARAMETERS},
    {"name": "open_gaps", "description": "未关闭缺口", "parameters": _TEAM_PARAMETERS},
    {"name": "confirmation_status", "description": "确认状态", "parameters": _TEAM_PARAMETERS},
    {"name": "publication_diff", "description": "版本差异", "parameters": _TEAM_PARAMETERS},
    {
        "name": "search_sop",
        "description": "检索制度/SOP",
        "parameters": {
            "type": "object",
            "properties": {
                "queries": {"type": "array", "items": {"type": "string"}},
                "top_k": {"type": "integer"},
            },
            "required": ["queries"],
        },
    },
]


class ToolResult(BaseModel):
    ok: bool
    data: dict = Field(default_factory=dict)
    summary: str = ""
    error: str | None = None


@dataclass
class ToolContext:
    session: AsyncSession
    identity: Identity
    kb: object | None = None


class TeamArg(BaseModel):
    model_config = ConfigDict(extra="forbid")

    team_id: str = Field(min_length=1, max_length=40)


class OpsArg(BaseModel):
    # ``ops_summary`` never scopes by team; a supplied team_id is accepted and ignored.
    model_config = ConfigDict(extra="forbid")

    team_id: str | None = Field(default=None, min_length=1, max_length=40)


_Query = Annotated[str, Field(min_length=1, max_length=200)]


class SearchArg(BaseModel):
    model_config = ConfigDict(extra="forbid")

    queries: list[_Query] = Field(min_length=1, max_length=3)
    top_k: int = Field(default=5, ge=1, le=10)


async def _managed_team_ids(
    session: AsyncSession, identity: Identity
) -> list[str] | None:
    if identity.is_admin:
        return None
    rows = await session.scalars(
        select(TeamManager.team_id).where(TeamManager.user_id == identity.user_id)
    )
    return list(rows.all())


async def _require_team(
    session: AsyncSession, identity: Identity, team_id: str
) -> Team:
    team = await session.get(Team, team_id)
    if team is None or not team.active:
        raise PermissionError("not_found")
    if identity.is_admin:
        return team
    row = await session.get(
        TeamManager, {"team_id": team_id, "user_id": identity.user_id}
    )
    if row is None:
        raise PermissionError("not_found")
    return team


async def _latest_publication(
    session: AsyncSession, team_id: str
) -> Publication | None:
    return await session.scalar(
        select(Publication)
        .where(Publication.team_id == team_id, Publication.status == "published")
        .order_by(Publication.published_at.desc(), Publication.version.desc())
        .limit(1)
    )


def _fail(error: str, summary: str) -> ToolResult:
    return ToolResult(ok=False, error=error, summary=summary)


async def _ops_summary(session: AsyncSession, identity: Identity) -> ToolResult:
    managed = await _managed_team_ids(session, identity)
    query = select(Team).where(Team.active.is_(True)).order_by(Team.name)
    if managed is not None:
        query = query.where(Team.id.in_(managed))
    teams = (await session.scalars(query)).all()
    items = []
    for team in teams:
        publication = await _latest_publication(session, team.id)
        counts = {"pending": 0, "confirmed": 0, "declined": 0}
        if publication is not None:
            rows = await session.execute(
                select(Confirmation.status, func.count())
                .where(Confirmation.publication_id == publication.id)
                .group_by(Confirmation.status)
            )
            counts.update({status: int(count) for status, count in rows.all()})
        pending_leaves = await session.scalar(
            select(func.count())
            .select_from(LeaveRequest)
            .where(
                LeaveRequest.team_id == team.id, LeaveRequest.status == "pending"
            )
        )
        pending_swaps = await session.scalar(
            select(func.count())
            .select_from(SwapRequest)
            .where(
                SwapRequest.team_id == team.id,
                SwapRequest.status == "pending_manager",
            )
        )
        items.append(
            {
                "team_id": team.id,
                "team_name": team.name,
                "publication_id": publication.id if publication else None,
                "version": publication.version if publication else None,
                "counts": counts,
                "pending_leaves": int(pending_leaves or 0),
                "pending_swaps": int(pending_swaps or 0),
            }
        )
    return ToolResult(
        ok=True, data={"items": items}, summary=f"{len(items)} 个团队的运营摘要"
    )


async def _team_members(session: AsyncSession, team_id: str) -> ToolResult:
    rows = (
        await session.scalars(
            select(Employee)
            .where(Employee.team_id == team_id, Employee.active.is_(True))
            .order_by(Employee.employee_no)
        )
    ).all()
    items = [
        {
            "employee_id": row.id,
            "employee_no": row.employee_no,
            "display_name": row.display_name,
            "skills": row.skills,
            "max_weekly_hours": row.max_weekly_hours,
        }
        for row in rows
    ]
    return ToolResult(
        ok=True, data={"items": items}, summary=f"{len(items)} 名在职员工"
    )


async def _team_schedule(session: AsyncSession, team_id: str) -> ToolResult:
    publication = await _latest_publication(session, team_id)
    if publication is None:
        return ToolResult(
            ok=True, data={"publication": None, "items": []}, summary="尚无已发布班表"
        )
    rows = (
        await session.scalars(
            select(Assignment)
            .where(Assignment.publication_id == publication.id)
            .order_by(Assignment.date, Assignment.start_time)
        )
    ).all()
    items = [
        {
            "employee_id": row.employee_id,
            "date": row.date.isoformat(),
            "shift_id": row.shift_id,
            "start_time": row.start_time,
            "end_time": row.end_time,
        }
        for row in rows
    ]
    return ToolResult(
        ok=True,
        data={
            "publication": {"id": publication.id, "version": publication.version},
            "items": items,
        },
        summary=f"版本 {publication.version}，{len(items)} 个班次",
    )


async def _pending_approvals(session: AsyncSession, team_id: str) -> ToolResult:
    leaves = (
        await session.scalars(
            select(LeaveRequest).where(
                LeaveRequest.team_id == team_id, LeaveRequest.status == "pending"
            )
        )
    ).all()
    swaps = (
        await session.scalars(
            select(SwapRequest).where(
                SwapRequest.team_id == team_id,
                SwapRequest.status == "pending_manager",
            )
        )
    ).all()
    data = {
        "leaves": [
            {
                "id": row.id,
                "employee_id": row.employee_id,
                "start_date": row.start_date.isoformat(),
                "end_date": row.end_date.isoformat(),
                "reason": row.reason,
            }
            for row in leaves
        ],
        "swaps": [
            {
                "id": row.id,
                "requester_id": row.requester_id,
                "target_employee_id": row.target_employee_id,
                "kind": row.kind,
                "date": row.date.isoformat(),
            }
            for row in swaps
        ],
    }
    return ToolResult(
        ok=True,
        data=data,
        summary=f"{len(leaves)} 条请假、{len(swaps)} 条换班待审批",
    )


async def _open_gaps(session: AsyncSession, team_id: str) -> ToolResult:
    publication = await _latest_publication(session, team_id)
    if publication is None:
        return ToolResult(ok=True, data={"items": []}, summary="尚无已发布班表")
    _, coverage = await gaps_api._coverage(session, publication)
    items = [row for row in coverage["items"] if row["gap"] > 0]
    return ToolResult(
        ok=True,
        data={"publication_id": publication.id, "items": items},
        summary=f"{len(items)} 个缺口",
    )


async def _confirmation_status(session: AsyncSession, team_id: str) -> ToolResult:
    publication = await _latest_publication(session, team_id)
    if publication is None:
        return ToolResult(ok=True, data={"items": []}, summary="尚无已发布班表")
    rows = (
        await session.scalars(
            select(Confirmation).where(
                Confirmation.publication_id == publication.id,
                Confirmation.status != "confirmed",
            )
        )
    ).all()
    items = [
        {"employee_id": row.employee_id, "status": row.status, "reason": row.reason}
        for row in rows
    ]
    return ToolResult(
        ok=True,
        data={"publication_id": publication.id, "items": items},
        summary=f"{len(items)} 人未确认或拒绝",
    )


async def _publication_diff(session: AsyncSession, team_id: str) -> ToolResult:
    publications = (
        await session.scalars(
            select(Publication)
            .where(Publication.team_id == team_id, Publication.status == "published")
            .order_by(Publication.published_at.desc(), Publication.version.desc())
            .limit(2)
        )
    ).all()
    if len(publications) < 2:
        current = publications[0] if publications else None
        return ToolResult(
            ok=True,
            data={
                "current": current.id if current else None,
                "previous": None,
                "added": [],
                "removed": [],
                "total_added": 0,
                "total_removed": 0,
                "truncated": False,
            },
            summary="只有一个发布版本" if current else "尚无已发布班表",
        )
    current, previous = publications[0], publications[1]

    async def keys(publication_id: str) -> set[tuple[str, str, str]]:
        rows = (
            await session.scalars(
                select(Assignment).where(Assignment.publication_id == publication_id)
            )
        ).all()
        return {(row.employee_id, row.date.isoformat(), row.shift_id) for row in rows}

    current_keys, previous_keys = await keys(current.id), await keys(previous.id)
    added_all = sorted(current_keys - previous_keys)
    removed_all = sorted(previous_keys - current_keys)
    total_added, total_removed = len(added_all), len(removed_all)
    added = added_all[:50]
    removed = removed_all[:50]
    truncated = total_added > len(added) or total_removed > len(removed)
    summary = f"新增 {total_added}、移除 {total_removed} 个班次"
    if truncated:
        summary += "（仅展示前 50 条）"
    return ToolResult(
        ok=True,
        data={
            "current": current.id,
            "previous": previous.id,
            "added": added,
            "removed": removed,
            "total_added": total_added,
            "total_removed": total_removed,
            "truncated": truncated,
        },
        summary=summary,
    )


async def _search_sop(ctx: ToolContext, arguments: dict) -> ToolResult:
    if ctx.kb is None:
        return _fail("kb_not_configured", "知识库未配置")
    try:
        payload = await ctx.kb.search(
            arguments["queries"],
            original_query=arguments["queries"][0],
            top_k=arguments["top_k"],
        )
    except KbNotConfigured:
        return _fail("kb_not_configured", "知识库未配置")
    except KbUpstreamError:
        return _fail("kb_upstream_error", "知识库暂时不可用")
    hits = payload.get("hits") or []
    return ToolResult(
        ok=True,
        data={"hits": hits, "corpus_version": payload.get("corpus_version")},
        summary=f"检索到 {len(hits)} 条制度片段",
    )


_HANDLERS = {
    "ops_summary": lambda ctx, args: _ops_summary(ctx.session, ctx.identity),
    "team_schedule": lambda ctx, args: _team_schedule(ctx.session, args["team_id"]),
    "team_members": lambda ctx, args: _team_members(ctx.session, args["team_id"]),
    "pending_approvals": lambda ctx, args: _pending_approvals(
        ctx.session, args["team_id"]
    ),
    "open_gaps": lambda ctx, args: _open_gaps(ctx.session, args["team_id"]),
    "confirmation_status": lambda ctx, args: _confirmation_status(
        ctx.session, args["team_id"]
    ),
    "publication_diff": lambda ctx, args: _publication_diff(
        ctx.session, args["team_id"]
    ),
    "search_sop": lambda ctx, args: _search_sop(ctx, args),
}


async def execute_tool(name: str, arguments: dict, ctx: ToolContext) -> ToolResult:
    handler = _HANDLERS.get(name)
    if handler is None:
        return _fail("unknown_tool", f"未知工具：{name}")
    try:
        if name == "search_sop":
            arguments = SearchArg.model_validate(arguments).model_dump()
        elif name == "ops_summary":
            arguments = OpsArg.model_validate(arguments).model_dump()
        else:
            arguments = TeamArg.model_validate(arguments).model_dump()
            await _require_team(ctx.session, ctx.identity, arguments["team_id"])
        return await handler(ctx, arguments)
    except PermissionError:
        return _fail("not_found", "团队不存在或无权限")
    except PydanticValidationError as exc:
        return _fail("invalid_arguments", f"参数无效：{exc}")
    except HTTPException as exc:
        # 工具内部复用的接口（如 gaps 覆盖率）会把脏班次时间转成 HTTPException；
        # 这里降级为工具错误，避免整轮助手请求 500。
        return _fail("invalid_data", f"数据异常：{exc.detail}")
