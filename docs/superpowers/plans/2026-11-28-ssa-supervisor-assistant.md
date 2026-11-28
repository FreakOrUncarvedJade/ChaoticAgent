# SSA Workforce Supervisor Assistant Implementation Plan（计划 3/4）

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在 workforce 内实现值班主管助手：只读工具循环、引用校验、对话 API、三张场景卡与 `shift_notes` 持久化。

**Architecture:** `workforce/assistant/` 分层：`clients`（调用网关与 kb）、`tools`（只读工具 + 团队过滤）、`loop`（有界循环 + 引用校验）、`scenes`（简报/交接班/通知）、`api`（路由 + 限流 + 审计）。对话历史由客户端持有。

**Tech Stack:** FastAPI、SQLAlchemy async、Pydantic v2、httpx、pytest；LLM 与 KB 全部用假实现或 `MockLlm`。

**Spec:** `docs/superpowers/specs/2026-11-28-ssa-workforce-supervisor-assistant-design.md`（§7、§8、§10、§11.1、§13）

**Series:** 第 3 份，依赖计划 1（网关）与计划 2（kb）；后续为 `2026-11-28-ssa-supervisor-assistant-ui-deploy.md`。

## Global Constraints

- 一期工具全部只读；除 `shift_notes` 外不得写库、发通知、改班表。
- 团队过滤：非 admin 只能访问 `team_managers` 中授权的团队；越权 404。
- 每回合 LLM ≤4 次、工具 ≤8 次；消息 ≤20 条、单条 ≤2000 字；工具结果 ≤8KB。
- 引用必须能在本回合 `search_sop` 结果中找到，否则剔除并 `citations_valid=false`。
- LLM/KB 失败显式暴露，不编造事实。
- 每次回合写 `audit_log`；不记录完整消息、密钥、思维链。

## Review Focus

- **越权**：主管传其他团队 `team_id` 必须 404，且不能泄露团队名。
- **工具参数**：未知工具名、未知字段、超长 query 必须拒绝并回灌一次，不能执行。
- **引用**：模型编造 chunk_id 必须被剔除，不能展示假出处。
- **最大轮次**：LLM 无限要工具时必须停止并返回部分结果，不能死循环。
- **降级**：KB 未配置时 `search_sop` 明确报错；场景卡 LLM 失败时用固定模板。

---

### Task 1: `ShiftNote` 模型、笔记 API 与审计

**Files:**
- Modify: `workforce/models.py`
- Create: `workforce/assistant/__init__.py`
- Create: `workforce/assistant/notes.py`
- Modify: `workforce/main.py`
- Test: `workforce/tests/test_shift_notes.py`

**Interfaces:**
- Produces: `ShiftNote` 表；`POST /workforce/api/assistant/notes`、`GET /workforce/api/assistant/notes`；审计 `assistant.note_saved`。

- [ ] **Step 1: 写失败测试**

```python
# workforce/tests/test_shift_notes.py
from workforce.auth import Identity, get_identity
from workforce.db import get_session as db_dep
from workforce.main import app
from workforce.models import AuditLog, ShiftNote, Team, TeamManager

import pytest
from httpx import ASGITransport
import httpx
from sqlalchemy import select


@pytest.fixture
async def client(session):
    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    app.dependency_overrides[get_identity] = lambda: Identity("u1", "E1", False)
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


async def _team(session):
    session.add(Team(id="t1", name="A店"))
    session.add(TeamManager(team_id="t1", user_id="u1"))
    await session.commit()


async def test_create_and_list_note(client, session):
    await _team(session)
    resp = await client.post(
        "/workforce/api/assistant/notes",
        json={
            "team_id": "t1",
            "kind": "handover",
            "note_date": "2026-11-28",
            "shift_id": "late",
            "content": {"summary": "正常交接"},
            "status": "final",
        },
    )
    assert resp.status_code == 201
    note_id = resp.json()["id"]

    listed = await client.get("/workforce/api/assistant/notes?team_id=t1&kind=handover")
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()["items"]] == [note_id]

    audits = (await session.scalars(select(AuditLog))).all()
    assert ("assistant.note_saved", note_id) in [(row.action, row.entity_id) for row in audits]


async def test_unmanaged_team_is_404(client, session):
    session.add(Team(id="t2", name="B店"))
    await session.commit()
    resp = await client.get("/workforce/api/assistant/notes?team_id=t2")
    assert resp.status_code == 404


async def test_invalid_kind_is_422(client, session):
    await _team(session)
    resp = await client.post(
        "/workforce/api/assistant/notes",
        json={"team_id": "t1", "kind": "other", "note_date": "2026-11-28", "content": {}},
    )
    assert resp.status_code == 422
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest workforce/tests/test_shift_notes.py -v`
Expected: FAIL（`ImportError: ShiftNote`）。

- [ ] **Step 3: 实现**

`workforce/models.py` 追加：

```python
class ShiftNote(Base):
    __tablename__ = "shift_notes"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    team_id: Mapped[str] = mapped_column(String(40), index=True)
    kind: Mapped[str] = mapped_column(String(16))
    note_date: Mapped[date] = mapped_column(Date)
    shift_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    author_user_id: Mapped[str] = mapped_column(String(40), index=True)
    content: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="final")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )
```

`workforce/assistant/notes.py`：

```python
from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from common.ids import new_id
from workforce.audit import record_audit
from workforce.auth import Identity, get_identity, require_team_manager
from workforce.db import get_session
from workforce.models import ShiftNote

router = APIRouter(prefix="/workforce/api/assistant", tags=["workforce-assistant"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
IdentityDep = Annotated[Identity, Depends(get_identity)]


class NoteIn(BaseModel):
    team_id: str = Field(min_length=1, max_length=40)
    kind: Literal["handover", "brief"]
    note_date: date
    shift_id: str | None = Field(default=None, max_length=40)
    content: dict
    status: Literal["draft", "final"] = "final"


def _payload(row: ShiftNote) -> dict:
    return {
        "id": row.id,
        "team_id": row.team_id,
        "kind": row.kind,
        "note_date": row.note_date.isoformat(),
        "shift_id": row.shift_id,
        "content": row.content,
        "status": row.status,
        "author_user_id": row.author_user_id,
        "created_at": row.created_at.isoformat(),
    }


@router.post("/notes", status_code=201)
async def create_note(body: NoteIn, session: SessionDep, identity: IdentityDep) -> dict:
    await require_team_manager(session, identity, body.team_id)
    row = ShiftNote(
        id=new_id("snt_"),
        team_id=body.team_id,
        kind=body.kind,
        note_date=body.note_date,
        shift_id=body.shift_id,
        author_user_id=identity.user_id,
        content=body.content,
        status=body.status,
    )
    session.add(row)
    record_audit(
        session,
        actor_user_id=identity.user_id,
        action="assistant.note_saved",
        entity="shift_note",
        entity_id=row.id,
        detail={"team_id": body.team_id, "kind": body.kind, "date": body.note_date.isoformat()},
    )
    await session.commit()
    return _payload(row)


@router.get("/notes")
async def list_notes(
    team_id: str, session: SessionDep, identity: IdentityDep, kind: str | None = None
) -> dict:
    await require_team_manager(session, identity, team_id)
    query = select(ShiftNote).where(ShiftNote.team_id == team_id)
    if kind is not None:
        if kind not in ("handover", "brief"):
            raise HTTPException(status_code=422, detail="invalid_kind")
        query = query.where(ShiftNote.kind == kind)
    rows = (await session.scalars(query.order_by(ShiftNote.created_at.desc()))).all()
    return {"items": [_payload(row) for row in rows]}
```

`workforce/main.py`：`from workforce.assistant import notes`，并 `app.include_router(notes.router)`。

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest workforce/tests/test_shift_notes.py -v`
Expected: 3 passed。

- [ ] **Step 5: 提交**

```bash
git add workforce/models.py workforce/assistant/__init__.py workforce/assistant/notes.py workforce/main.py workforce/tests/test_shift_notes.py
git commit -m "feat: persist assistant shift notes with audit"
```

---

### Task 2: 网关与知识库客户端

**Files:**
- Modify: `common/errors.py`
- Create: `workforce/assistant/clients.py`
- Test: `workforce/tests/test_assistant_clients.py`

**Interfaces:**
- Produces: `LlmGateway.complete(purpose, data) -> dict`、`KbClient.search(queries, original_query, top_k) -> dict`、`KbUpstreamError`、`KbNotConfigured`。

- [ ] **Step 1: 写失败测试（respx）**

```python
# workforce/tests/test_assistant_clients.py
import httpx
import pytest
import respx

from common.errors import AssistantUpstreamError
from workforce.assistant.clients import KbClient, KbNotConfigured, LlmGateway


@respx.mock
async def test_gateway_returns_full_response():
    respx.post("http://orchestrator/v1/internal/llm/complete").mock(
        return_value=httpx.Response(
            200, json={"output": {"say": "好的"}, "model": "mock", "prompt_version": "v1"}
        )
    )
    gateway = LlmGateway("http://orchestrator", "token")
    body = await gateway.complete("supervisor_turn", {})
    assert body["output"] == {"say": "好的"}
    assert body["prompt_version"] == "v1"


@respx.mock
async def test_gateway_maps_upstream_error():
    respx.post("http://orchestrator/v1/internal/llm/complete").mock(
        return_value=httpx.Response(502, json={"code": "assistant_upstream_error"})
    )
    gateway = LlmGateway("http://orchestrator", "token")
    with pytest.raises(AssistantUpstreamError):
        await gateway.complete("supervisor_turn", {})


async def test_kb_without_url_fails_loud():
    client = KbClient("", "token")
    with pytest.raises(KbNotConfigured):
        await client.search(["客诉"], original_query="客诉")


@respx.mock
async def test_kb_returns_hits():
    respx.post("http://kb/internal/kb/search").mock(
        return_value=httpx.Response(200, json={"hits": [], "corpus_version": "x"})
    )
    client = KbClient("http://kb", "token")
    assert await client.search(["客诉"], original_query="客诉")["corpus_version"] == "x"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest workforce/tests/test_assistant_clients.py -v`
Expected: FAIL（`ImportError`）。

- [ ] **Step 3: 实现**

`common/errors.py` 追加：

```python
class KbUpstreamError(UpstreamError):
    code = "kb_upstream_error"


class KbNotConfigured(SsaError):
    code, http_status = "kb_not_configured", 503
```

`workforce/assistant/clients.py`：

```python
import httpx

from common.errors import AssistantUpstreamError, KbNotConfigured, KbUpstreamError

_HEADER = "X-SSA-Service-Token"


class LlmGateway:
    def __init__(self, base_url: str, token: str, timeout_s: float = 45.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout_s = timeout_s

    async def complete(self, purpose: str, data: dict) -> dict:
        try:
            async with httpx.AsyncClient(timeout=self.timeout_s) as client:
                resp = await client.post(
                    f"{self.base_url}/v1/internal/llm/complete",
                    json={"purpose": purpose, "input": data},
                    headers={_HEADER: self.token},
                )
        except httpx.HTTPError as exc:
            raise AssistantUpstreamError("AI 助手暂时不可用", details={"error": str(exc)}) from exc
        if resp.status_code >= 400:
            raise AssistantUpstreamError(
                "AI 助手暂时不可用", details={"status": resp.status_code}
            )
        return resp.json()


class KbClient:
    def __init__(self, base_url: str, token: str, timeout_s: float = 30.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout_s = timeout_s

    async def search(self, queries: list[str], *, original_query: str, top_k: int = 5) -> dict:
        if not self.base_url:
            raise KbNotConfigured("知识库未配置")
        try:
            async with httpx.AsyncClient(timeout=self.timeout_s) as client:
                resp = await client.post(
                    f"{self.base_url}/internal/kb/search",
                    json={"queries": queries, "original_query": original_query, "top_k": top_k},
                    headers={_HEADER: self.token},
                )
        except httpx.HTTPError as exc:
            raise KbUpstreamError("知识库暂时不可用", details={"error": str(exc)}) from exc
        if resp.status_code >= 400:
            raise KbUpstreamError("知识库暂时不可用", details={"status": resp.status_code})
        return resp.json()
```

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest workforce/tests/test_assistant_clients.py -v`
Expected: 4 passed。

- [ ] **Step 5: 提交**

```bash
git add common/errors.py workforce/assistant/clients.py workforce/tests/test_assistant_clients.py
git commit -m "feat: add the assistant llm and kb clients"
```

---

### Task 3: 只读工具注册表与团队过滤

**Files:**
- Create: `workforce/assistant/tools.py`
- Test: `workforce/tests/test_assistant_tools.py`

**Interfaces:**
- Produces: `TOOL_DEFINITIONS`、`ToolContext(session, identity, kb)`、`ToolResult(ok, data, summary, error)`、`execute_tool(name, arguments, ctx) -> ToolResult`。

- [ ] **Step 1: 写失败测试**

```python
# workforce/tests/test_assistant_tools.py
from datetime import date

import pytest

from workforce.assistant.tools import ToolContext, execute_tool
from workforce.auth import Identity
from workforce.models import Employee, Publication, Team, TeamManager


async def _seed(session):
    session.add(Team(id="t1", name="A店"))
    session.add(TeamManager(team_id="t1", user_id="u1"))
    session.add(Employee(id="e1", user_id="u9", team_id="t1", employee_no="E1", display_name="张三"))
    session.add(
        Publication(id="p1", team_id="t1", session_id="s1", version=1,
                    period_start=date(2026, 11, 24), days=7, payload={}, result_hash="h")
    )
    await session.commit()


async def test_unknown_tool_is_rejected(session):
    await _seed(session)
    ctx = ToolContext(session=session, identity=Identity("u1", "E1", False), kb=None)
    result = await execute_tool("drop_table", {}, ctx)
    assert result.ok is False
    assert result.error == "unknown_tool"


async def test_team_members_returns_roster(session):
    await _seed(session)
    ctx = ToolContext(session=session, identity=Identity("u1", "E1", False), kb=None)
    result = await execute_tool("team_members", {"team_id": "t1"}, ctx)
    assert result.ok is True
    assert result.data["items"][0]["display_name"] == "张三"


async def test_unmanaged_team_is_rejected(session):
    await _seed(session)
    session.add(Team(id="t2", name="B店"))
    await session.commit()
    ctx = ToolContext(session=session, identity=Identity("u1", "E1", False), kb=None)
    result = await execute_tool("team_members", {"team_id": "t2"}, ctx)
    assert result.ok is False
    assert result.error == "not_found"


async def test_search_sop_without_kb_reports_not_configured(session):
    ctx = ToolContext(session=session, identity=Identity("u1", "E1", False), kb=None)
    result = await execute_tool("search_sop", {"queries": ["客诉"]}, ctx)
    assert result.ok is False
    assert result.error == "kb_not_configured"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest workforce/tests/test_assistant_tools.py -v`
Expected: FAIL（`ImportError`）。

- [ ] **Step 3: 实现**

`workforce/assistant/tools.py`：

```python
import json
from dataclasses import dataclass, field

from pydantic import BaseModel, Field, ValidationError as PydanticValidationError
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

TOOL_DEFINITIONS = [
    {"name": "ops_summary", "description": "团队运营摘要", "parameters": {"type": "object", "properties": {}}},
    {"name": "team_schedule", "description": "当前发布班表", "parameters": {"type": "object", "properties": {"team_id": {"type": "string"}}, "required": ["team_id"]}},
    {"name": "team_members", "description": "团队成员", "parameters": {"type": "object", "properties": {"team_id": {"type": "string"}}, "required": ["team_id"]}},
    {"name": "pending_approvals", "description": "待审批请假与换班", "parameters": {"type": "object", "properties": {"team_id": {"type": "string"}}, "required": ["team_id"]}},
    {"name": "open_gaps", "description": "未关闭缺口", "parameters": {"type": "object", "properties": {"team_id": {"type": "string"}}, "required": ["team_id"]}},
    {"name": "confirmation_status", "description": "确认状态", "parameters": {"type": "object", "properties": {"team_id": {"type": "string"}}, "required": ["team_id"]}},
    {"name": "publication_diff", "description": "版本差异", "parameters": {"type": "object", "properties": {"team_id": {"type": "string"}}, "required": ["team_id"]}},
    {"name": "search_sop", "description": "检索制度/SOP", "parameters": {"type": "object", "properties": {"queries": {"type": "array", "items": {"type": "string"}}, "top_k": {"type": "integer"}}, "required": ["queries"]}},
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
    team_id: str = Field(min_length=1, max_length=40)


class SearchArg(BaseModel):
    queries: list[str] = Field(min_length=1, max_length=3)
    top_k: int = Field(default=5, ge=1, le=10)


async def _managed_team_ids(session: AsyncSession, identity: Identity) -> list[str] | None:
    if identity.is_admin:
        return None
    rows = await session.scalars(
        select(TeamManager.team_id).where(TeamManager.user_id == identity.user_id)
    )
    return list(rows.all())


async def _require_team(session: AsyncSession, identity: Identity, team_id: str) -> Team:
    team = await session.get(Team, team_id)
    if team is None or not team.active:
        raise PermissionError("not_found")
    if identity.is_admin:
        return team
    row = await session.get(TeamManager, {"team_id": team_id, "user_id": identity.user_id})
    if row is None:
        raise PermissionError("not_found")
    return team


async def _latest_publication(session: AsyncSession, team_id: str) -> Publication | None:
    return await session.scalar(
        select(Publication)
        .where(Publication.team_id == team_id, Publication.status == "published")
        .order_by(Publication.published_at.desc(), Publication.version.desc())
        .limit(1)
    )


def _fail(error: str, summary: str) -> ToolResult:
    return ToolResult(ok=False, error=error, summary=summary)


async def _ops_summary(session, identity) -> ToolResult:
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
            select(func.count()).select_from(LeaveRequest).where(
                LeaveRequest.team_id == team.id, LeaveRequest.status == "pending"
            )
        )
        pending_swaps = await session.scalar(
            select(func.count()).select_from(SwapRequest).where(
                SwapRequest.team_id == team.id, SwapRequest.status == "pending_manager"
            )
        )
        items.append({
            "team_id": team.id,
            "team_name": team.name,
            "publication_id": publication.id if publication else None,
            "version": publication.version if publication else None,
            "counts": counts,
            "pending_leaves": int(pending_leaves or 0),
            "pending_swaps": int(pending_swaps or 0),
        })
    return ToolResult(ok=True, data={"items": items}, summary=f"{len(items)} 个团队的运营摘要")


async def _team_members(session, team_id) -> ToolResult:
    rows = (await session.scalars(
        select(Employee).where(Employee.team_id == team_id, Employee.active.is_(True)).order_by(Employee.employee_no)
    )).all()
    items = [
        {"employee_id": row.id, "employee_no": row.employee_no, "display_name": row.display_name,
         "skills": row.skills, "max_weekly_hours": row.max_weekly_hours}
        for row in rows
    ]
    return ToolResult(ok=True, data={"items": items}, summary=f"{len(items)} 名在职员工")


async def _team_schedule(session, team_id) -> ToolResult:
    publication = await _latest_publication(session, team_id)
    if publication is None:
        return ToolResult(ok=True, data={"publication": None, "items": []}, summary="尚无已发布班表")
    rows = (await session.scalars(
        select(Assignment).where(Assignment.publication_id == publication.id).order_by(Assignment.date, Assignment.start_time)
    )).all()
    items = [
        {"employee_id": row.employee_id, "date": row.date.isoformat(), "shift_id": row.shift_id,
         "start_time": row.start_time, "end_time": row.end_time}
        for row in rows
    ]
    return ToolResult(ok=True, data={"publication": {"id": publication.id, "version": publication.version}, "items": items},
                      summary=f"版本 {publication.version}，{len(items)} 个班次")


async def _pending_approvals(session, team_id) -> ToolResult:
    leaves = (await session.scalars(
        select(LeaveRequest).where(LeaveRequest.team_id == team_id, LeaveRequest.status == "pending")
    )).all()
    swaps = (await session.scalars(
        select(SwapRequest).where(SwapRequest.team_id == team_id, SwapRequest.status == "pending_manager")
    )).all()
    data = {
        "leaves": [{"id": row.id, "employee_id": row.employee_id, "start_date": row.start_date.isoformat(),
                    "end_date": row.end_date.isoformat(), "reason": row.reason} for row in leaves],
        "swaps": [{"id": row.id, "requester_id": row.requester_id, "target_employee_id": row.target_employee_id,
                   "kind": row.kind, "date": row.date.isoformat()} for row in swaps],
    }
    return ToolResult(ok=True, data=data, summary=f"{len(leaves)} 条请假、{len(swaps)} 条换班待审批")


async def _open_gaps(session, team_id) -> ToolResult:
    publication = await _latest_publication(session, team_id)
    if publication is None:
        return ToolResult(ok=True, data={"items": []}, summary="尚无已发布班表")
    _, coverage = await gaps_api._coverage(session, publication)
    items = [row for row in coverage["items"] if row["gap"] > 0]
    return ToolResult(ok=True, data={"publication_id": publication.id, "items": items},
                      summary=f"{len(items)} 个缺口")


async def _confirmation_status(session, team_id) -> ToolResult:
    publication = await _latest_publication(session, team_id)
    if publication is None:
        return ToolResult(ok=True, data={"items": []}, summary="尚无已发布班表")
    rows = (await session.scalars(
        select(Confirmation).where(Confirmation.publication_id == publication.id,
                                   Confirmation.status != "confirmed")
    )).all()
    items = [{"employee_id": row.employee_id, "status": row.status, "reason": row.reason} for row in rows]
    return ToolResult(ok=True, data={"publication_id": publication.id, "items": items},
                      summary=f"{len(items)} 人未确认或拒绝")


async def _publication_diff(session, team_id) -> ToolResult:
    publications = (await session.scalars(
        select(Publication).where(Publication.team_id == team_id, Publication.status == "published")
        .order_by(Publication.published_at.desc(), Publication.version.desc()).limit(2)
    )).all()
    if len(publications) < 2:
        return ToolResult(ok=True, data={"current": publications[0].id if publications else None, "previous": None, "added": [], "removed": []},
                          summary="只有一个发布版本")
    current, previous = publications[0], publications[1]
    async def keys(publication_id):
        rows = (await session.scalars(select(Assignment).where(Assignment.publication_id == publication_id))).all()
        return {(row.employee_id, row.date.isoformat(), row.shift_id) for row in rows}
    current_keys, previous_keys = await keys(current.id), await keys(previous.id)
    added = sorted(current_keys - previous_keys)[:50]
    removed = sorted(previous_keys - current_keys)[:50]
    return ToolResult(ok=True, data={"current": current.id, "previous": previous.id, "added": added, "removed": removed},
                      summary=f"新增 {len(added)}、移除 {len(removed)} 个班次")


async def _search_sop(ctx: ToolContext, arguments: dict) -> ToolResult:
    if ctx.kb is None:
        return _fail("kb_not_configured", "知识库未配置")
    try:
        payload = await ctx.kb.search(arguments["queries"], original_query=arguments["queries"][0], top_k=arguments["top_k"])
    except KbNotConfigured:
        return _fail("kb_not_configured", "知识库未配置")
    except KbUpstreamError:
        return _fail("kb_upstream_error", "知识库暂时不可用")
    hits = payload.get("hits") or []
    return ToolResult(ok=True, data={"hits": hits, "corpus_version": payload.get("corpus_version")},
                      summary=f"检索到 {len(hits)} 条制度片段")


_HANDLERS = {
    "ops_summary": lambda ctx, args: _ops_summary(ctx.session, ctx.identity),
    "team_schedule": lambda ctx, args: _team_schedule(ctx.session, args["team_id"]),
    "team_members": lambda ctx, args: _team_members(ctx.session, args["team_id"]),
    "pending_approvals": lambda ctx, args: _pending_approvals(ctx.session, args["team_id"]),
    "open_gaps": lambda ctx, args: _open_gaps(ctx.session, args["team_id"]),
    "confirmation_status": lambda ctx, args: _confirmation_status(ctx.session, args["team_id"]),
    "publication_diff": lambda ctx, args: _publication_diff(ctx.session, args["team_id"]),
    "search_sop": lambda ctx, args: _search_sop(ctx, args),
}


async def execute_tool(name: str, arguments: dict, ctx: ToolContext) -> ToolResult:
    handler = _HANDLERS.get(name)
    if handler is None:
        return _fail("unknown_tool", f"未知工具：{name}")
    try:
        if name == "search_sop":
            arguments = SearchArg.model_validate(arguments).model_dump()
        elif name != "ops_summary":
            arguments = TeamArg.model_validate(arguments).model_dump()
            await _require_team(ctx.session, ctx.identity, arguments["team_id"])
    except PermissionError:
        return _fail("not_found", "团队不存在或无权限")
    except PydanticValidationError as exc:
        return _fail("invalid_arguments", str(exc))
    return await handler(ctx, arguments)
```

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest workforce/tests/test_assistant_tools.py -v`
Expected: 4 passed。

- [ ] **Step 5: 提交**

```bash
git add workforce/assistant/tools.py workforce/tests/test_assistant_tools.py
git commit -m "feat: add the read-only assistant tools"
```

---

### Task 4: 有界循环与引用校验

**Files:**
- Create: `workforce/assistant/loop.py`
- Test: `workforce/tests/test_assistant_loop.py`

**Interfaces:**
- Produces: `run_turn(messages, ctx, gateway) -> dict`，返回 `{reply, tool_calls, citations, citations_valid, model, prompt_version, degraded}`。

- [ ] **Step 1: 写失败测试**

```python
# workforce/tests/test_assistant_loop.py
from datetime import date

import pytest

from workforce.assistant.loop import run_turn
from workforce.assistant.tools import ToolContext
from workforce.auth import Identity
from workforce.models import Employee, Team, TeamManager


class FakeGateway:
    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.calls = []

    async def complete(self, purpose, data):
        self.calls.append(purpose)
        return {"output": self.outputs.pop(0), "model": "mock", "prompt_version": "v1", "latency_ms": 1}


class FakeKb:
    async def search(self, queries, *, original_query, top_k=5):
        return {"hits": [{"chunk_id": "a" * 16, "content": "客诉由主管处理", "source": "complaint.md",
                          "heading": "受理", "score": 0.9}], "corpus_version": "v1"}


async def _seed(session):
    session.add(Team(id="t1", name="A店"))
    session.add(TeamManager(team_id="t1", user_id="u1"))
    await session.commit()


async def test_tool_call_then_reply(session):
    await _seed(session)
    gateway = FakeGateway([
        {"say": "", "tool_call": {"name": "team_members", "arguments": {"team_id": "t1"}}},
        {"say": "当前没有员工。", "tool_call": None},
    ])
    ctx = ToolContext(session=session, identity=Identity("u1", "E1", False), kb=None)
    result = await run_turn([{"role": "user", "content": "团队有哪些人？"}], ctx, gateway)
    assert result["reply"] == "当前没有员工。"
    assert result["tool_calls"][0]["name"] == "team_members"


async def test_max_iterations_stops(session):
    await _seed(session)
    call = {"say": "", "tool_call": {"name": "team_members", "arguments": {"team_id": "t1"}}}
    gateway = FakeGateway([call] * 10)
    ctx = ToolContext(session=session, identity=Identity("u1", "E1", False), kb=None)
    result = await run_turn([{"role": "user", "content": "循环"}], ctx, gateway)
    assert len(gateway.calls) == 4
    assert "缩小" in result["reply"]


async def test_citations_are_validated(session):
    await _seed(session)
    chunk = "a" * 16
    gateway = FakeGateway([
        {"say": "", "tool_call": {"name": "search_sop", "arguments": {"queries": ["客诉"]}}},
        {"say": f"按制度处理 [{chunk}]，另见 [{'b' * 16}]。", "tool_call": None},
    ])
    ctx = ToolContext(session=session, identity=Identity("u1", "E1", False), kb=FakeKb())
    result = await run_turn([{"role": "user", "content": "客诉怎么处理？"}], ctx, gateway)
    assert result["citations_valid"] is False
    assert [item["chunk_id"] for item in result["citations"]] == [chunk]
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest workforce/tests/test_assistant_loop.py -v`
Expected: FAIL（`ImportError`）。

- [ ] **Step 3: 实现**

`workforce/assistant/loop.py`：

```python
import json
import re

from workforce.assistant.tools import TOOL_DEFINITIONS, ToolContext, execute_tool

MAX_LLM_CALLS = 4
MAX_TOOL_CALLS = 8
MAX_REPLY_CHARS = 2000
MAX_TOOL_BYTES = 8192
_CITATION = re.compile(r"\[([0-9a-f]{16})\]")


def _hits_from(traces: list[dict]) -> dict[str, dict]:
    hits: dict[str, dict] = {}
    for trace in traces:
        for hit in trace.get("hits") or []:
            hits.setdefault(hit["chunk_id"], hit)
    return hits


async def run_turn(messages: list[dict], ctx: ToolContext, gateway) -> dict:
    history = [
        {"role": message["role"], "content": str(message["content"])[:2000]}
        for message in messages[-20:]
    ]
    traces: list[dict] = []
    result: dict = {}
    last_model = ""
    last_version = ""
    last_latency = 0
    for _ in range(MAX_LLM_CALLS):
        response = await gateway.complete(
            "supervisor_turn",
            {
                "messages": history,
                "tools": TOOL_DEFINITIONS,
                "team_context": {"team_id": "", "team_name": ""},
            },
        )
        last_model = response.get("model", "")
        last_version = response.get("prompt_version", "")
        last_latency = int(response.get("latency_ms") or 0)
        output = response.get("output") or {}
        tool_call = output.get("tool_call")
        if not tool_call:
            result = {"reply": str(output.get("say") or "").strip()[:MAX_REPLY_CHARS] or "请补充更多信息。"}
            break
        if len(traces) >= MAX_TOOL_CALLS:
            result = {"reply": "工具调用次数已达上限，请缩小问题范围。"}
            break
        tool_result = await execute_tool(tool_call.get("name", ""), tool_call.get("arguments") or {}, ctx)
        traces.append({
            "name": tool_call.get("name", ""),
            "ok": tool_result.ok,
            "summary": tool_result.summary,
            "hits": tool_result.data.get("hits") if tool_result.ok else None,
        })
        history.append({
            "role": "tool",
            "name": tool_call.get("name", ""),
            "content": json.dumps(tool_result.model_dump(), ensure_ascii=False)[:MAX_TOOL_BYTES],
        })
    else:
        result = {"reply": "本轮未能完成，请缩小问题范围。"}

    hits = _hits_from(traces)
    cited = set(_CITATION.findall(result.get("reply", "")))
    citations = [hit for chunk_id, hit in hits.items() if chunk_id in cited]
    return {
        "reply": result["reply"],
        "tool_calls": [{key: trace[key] for key in ("name", "ok", "summary")} for trace in traces],
        "citations": citations,
        "citations_valid": cited <= set(hits),
        "model": last_model,
        "prompt_version": last_version,
        "latency_ms": last_latency,
        "degraded": False,
    }
```

注意：`output` 在循环外引用不安全；实现时把最后一轮的 `model` 保存到局部变量 `last_model`，返回时使用它。

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest workforce/tests/test_assistant_loop.py -v`
Expected: 3 passed。

- [ ] **Step 5: 提交**

```bash
git add workforce/assistant/loop.py workforce/tests/test_assistant_loop.py
git commit -m "feat: add the bounded assistant tool loop"
```

---

### Task 5: 对话 API、限流与审计

**Files:**
- Create: `workforce/assistant/api.py`
- Modify: `workforce/main.py`
- Test: `workforce/tests/test_assistant_api.py`

**Interfaces:**
- Consumes: `run_turn`、`ToolContext`、`LlmGateway`、`KbClient`。
- Produces: `POST /workforce/api/assistant/chat`。

- [ ] **Step 1: 写失败测试**

```python
# workforce/tests/test_assistant_api.py
import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy import select

from workforce.assistant import api as assistant_api
from workforce.auth import Identity, get_identity
from workforce.db import get_session as db_dep
from workforce.main import app
from workforce.models import AuditLog, Team, TeamManager


class FakeGateway:
    async def complete(self, purpose, data):
        return {
            "output": {"say": "今天没有待处理事项。", "tool_call": None},
            "model": "mock",
            "prompt_version": "v1",
            "latency_ms": 1,
        }


@pytest.fixture
async def client(session, monkeypatch):
    async def dep():
        yield session
    app.dependency_overrides[db_dep] = dep
    app.dependency_overrides[get_identity] = lambda: Identity("u1", "E1", False)
    monkeypatch.setattr(assistant_api, "build_gateway", lambda: FakeGateway())
    monkeypatch.setattr(assistant_api, "build_kb", lambda: None)
    assistant_api.reset_rate_limit()
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


async def _seed(session):
    session.add(Team(id="t1", name="A店"))
    session.add(TeamManager(team_id="t1", user_id="u1"))
    await session.commit()


async def test_chat_returns_reply_and_audit(client, session):
    await _seed(session)
    resp = await client.post(
        "/workforce/api/assistant/chat",
        json={"messages": [{"role": "user", "content": "今天有什么要处理的？"}], "team_id": "t1"},
    )
    assert resp.status_code == 200
    assert resp.json()["reply"]
    audits = (await session.scalars(select(AuditLog))).all()
    assert any(row.action == "assistant.turn" for row in audits)


async def test_chat_rejects_unmanaged_team(client, session):
    session.add(Team(id="t2", name="B店"))
    await session.commit()
    resp = await client.post(
        "/workforce/api/assistant/chat",
        json={"messages": [{"role": "user", "content": "hi"}], "team_id": "t2"},
    )
    assert resp.status_code == 404
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest workforce/tests/test_assistant_api.py -v`
Expected: FAIL（`ModuleNotFoundError`）。

- [ ] **Step 3: 实现**

`workforce/assistant/api.py`：

```python
import time
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from workforce.assistant.clients import KbClient, LlmGateway
from workforce.assistant.loop import run_turn
from workforce.assistant.tools import ToolContext
from workforce.audit import record_audit
from workforce.auth import Identity, get_identity, require_team_manager
from workforce.config import get_workforce_settings
from workforce.db import get_session

router = APIRouter(prefix="/workforce/api/assistant", tags=["workforce-assistant"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
IdentityDep = Annotated[Identity, Depends(get_identity)]

_LIMIT = 20
_WINDOW_S = 60.0
_attempts: dict[str, list[float]] = {}


def reset_rate_limit() -> None:
    _attempts.clear()


def _check_rate_limit(user_id: str) -> None:
    now = time.monotonic()
    stamps = [stamp for stamp in _attempts.get(user_id, []) if now - stamp < _WINDOW_S]
    if len(stamps) >= _LIMIT:
        raise HTTPException(status_code=429, detail="assistant_rate_limited")
    stamps.append(now)
    _attempts[user_id] = stamps


def build_gateway() -> LlmGateway:
    settings = get_workforce_settings()
    return LlmGateway(settings.orchestrator_url, settings.service_token)


def build_kb() -> KbClient | None:
    settings = get_workforce_settings()
    if not settings.kb_url:
        return None
    return KbClient(settings.kb_url, settings.service_token)


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=2000)


class ChatIn(BaseModel):
    messages: list[ChatMessage] = Field(min_length=1, max_length=20)
    team_id: str = Field(min_length=1, max_length=40)


@router.post("/chat")
async def chat(body: ChatIn, session: SessionDep, identity: IdentityDep) -> dict:
    _check_rate_limit(identity.user_id)
    await require_team_manager(session, identity, body.team_id)
    ctx = ToolContext(session=session, identity=identity, kb=build_kb())
    result = await run_turn([message.model_dump() for message in body.messages], ctx, build_gateway())
    record_audit(
        session,
        actor_user_id=identity.user_id,
        action="assistant.turn",
        entity="team",
        entity_id=body.team_id,
        detail={
            "purpose": "supervisor_turn",
            "tools": [trace["name"] for trace in result["tool_calls"]],
            "model": result["model"],
            "prompt_version": result["prompt_version"],
            "latency_ms": result["latency_ms"],
            "citations": [item["chunk_id"] for item in result["citations"]],
            "citations_valid": result["citations_valid"],
        },
    )
    await session.commit()
    return result
```

`workforce/config.py` 增加 `kb_url: str = ""`。

`workforce/main.py`：`from workforce.assistant import api as assistant_api`，并 `app.include_router(assistant_api.router)`。

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest workforce/tests/test_assistant_api.py -v`
Expected: 2 passed。

- [ ] **Step 5: 提交**

```bash
git add workforce/assistant/api.py workforce/config.py workforce/main.py workforce/tests/test_assistant_api.py
git commit -m "feat: expose the supervisor assistant chat endpoint"
```

---

### Task 6: 场景卡（简报/交接班/催确认）

**Files:**
- Create: `workforce/assistant/scenes.py`
- Modify: `workforce/assistant/api.py`
- Test: `workforce/tests/test_assistant_scenes.py`

**Interfaces:**
- Produces: `POST /workforce/api/assistant/brief`、`/handover/draft`、`/notice/draft`。

- [ ] **Step 1: 写失败测试**

```python
# workforce/tests/test_assistant_scenes.py
import httpx
import pytest
from httpx import ASGITransport

from workforce.assistant import api as assistant_api
from workforce.auth import Identity, get_identity
from workforce.db import get_session as db_dep
from workforce.main import app
from workforce.models import Team, TeamManager


class FakeGateway:
    async def complete(self, purpose, data):
        if purpose == "supervisor_brief":
            output = {"title": "今日简报", "summary": "无待处理", "highlights": [], "risks": [], "actions": [], "citation_ids": []}
        elif purpose == "supervisor_handover":
            output = {"summary": "正常交接", "key_events": [], "pending_items": [], "next_shift_notes": [], "checklist": []}
        else:
            output = {"title": "请确认班表", "body": "请尽快确认。"}
        return {"output": output, "model": "mock", "prompt_version": "v1", "latency_ms": 1}


@pytest.fixture
async def client(session, monkeypatch):
    async def dep():
        yield session
    app.dependency_overrides[db_dep] = dep
    app.dependency_overrides[get_identity] = lambda: Identity("u1", "E1", False)
    monkeypatch.setattr(assistant_api, "build_gateway", lambda: FakeGateway())
    monkeypatch.setattr(assistant_api, "build_kb", lambda: None)
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


async def _seed(session):
    session.add(Team(id="t1", name="A店"))
    session.add(TeamManager(team_id="t1", user_id="u1"))
    await session.commit()


async def test_brief_returns_facts_and_narrative(client, session):
    await _seed(session)
    resp = await client.post("/workforce/api/assistant/brief", json={"team_id": "t1", "date": "2026-11-28"})
    assert resp.status_code == 200
    assert resp.json()["narrative"]["title"] == "今日简报"
    assert "facts" in resp.json()


async def test_handover_draft_returns_sections(client, session):
    await _seed(session)
    resp = await client.post(
        "/workforce/api/assistant/handover/draft",
        json={"team_id": "t1", "date": "2026-11-28", "shift_id": "late", "free_text": "设备正常"},
    )
    assert resp.status_code == 200
    assert resp.json()["content"]["summary"] == "正常交接"


async def test_notice_draft_lists_recipients(client, session):
    await _seed(session)
    resp = await client.post("/workforce/api/assistant/notice/draft", json={"team_id": "t1"})
    assert resp.status_code == 200
    assert resp.json()["title"] == "请确认班表"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest workforce/tests/test_assistant_scenes.py -v`
Expected: FAIL（404）。

- [ ] **Step 3: 实现**

`workforce/assistant/scenes.py`：

```python
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from common.errors import AssistantUpstreamError
from workforce.assistant.tools import _latest_publication, _ops_summary
from workforce.auth import Identity
from workforce.models import Confirmation, Employee


async def collect_facts(session: AsyncSession, identity: Identity, team_id: str) -> dict:
    summary = await _ops_summary(session, identity)
    publication = await _latest_publication(session, team_id)
    pending: list[dict] = []
    if publication is not None:
        rows = (await session.scalars(
            select(Confirmation).where(Confirmation.publication_id == publication.id,
                                       Confirmation.status == "pending")
        )).all()
        pending = [{"employee_id": row.employee_id, "status": row.status} for row in rows]
    return {"ops": summary.data, "publication_id": publication.id if publication else None, "pending": pending}


async def brief(session, identity, team_id: str, day: date, gateway) -> dict:
    facts = await collect_facts(session, identity, team_id)
    try:
        narrative = (await gateway.complete("supervisor_brief", {"facts": facts, "date": day.isoformat()}))["output"]
        degraded = False
    except AssistantUpstreamError:
        narrative = {
            "title": f"{day.isoformat()} 今日简报",
            "summary": f"未确认 {len(facts['pending'])} 人。",
            "highlights": [],
            "risks": [f"未确认 {len(facts['pending'])} 人"] if facts["pending"] else [],
            "actions": ["查看未确认名单并提醒"] if facts["pending"] else [],
            "citation_ids": [],
        }
        degraded = True
    return {"facts": facts, "narrative": narrative, "degraded": degraded}


async def handover(session, identity, team_id: str, day: date, shift_id: str | None,
                   free_text: str, gateway) -> dict:
    facts = await collect_facts(session, identity, team_id)
    try:
        content = (await gateway.complete(
            "supervisor_handover",
            {"facts": facts, "free_text": free_text, "date": day.isoformat(), "shift_id": shift_id},
        ))["output"]
        degraded = False
    except AssistantUpstreamError:
        content = {
            "summary": free_text[:200] or "无",
            "key_events": [],
            "pending_items": [],
            "next_shift_notes": [],
            "checklist": [],
        }
        degraded = True
    return {"content": content, "facts": facts, "degraded": degraded}


async def notice(session, identity, team_id: str, tone: str, gateway) -> dict:
    publication = await _latest_publication(session, team_id)
    if publication is None:
        return {"title": "请确认班表", "body": "当前没有已发布班表。", "recipients": []}
    rows = (await session.scalars(
        select(Confirmation).where(Confirmation.publication_id == publication.id,
                                   Confirmation.status == "pending")
    )).all()
    employee_ids = {row.employee_id for row in rows}
    employees = (await session.scalars(select(Employee).where(Employee.id.in_(employee_ids)))).all()
    recipients = [{"employee_id": row.id, "display_name": row.display_name} for row in employees]
    try:
        draft = (await gateway.complete(
            "supervisor_notice",
            {"recipients": recipients, "facts": {"publication_id": publication.id}, "tone": tone},
        ))["output"]
    except AssistantUpstreamError:
        draft = {"title": "请确认班表", "body": "请尽快确认本期班表。"}
    return {"title": draft["title"], "body": draft["body"], "recipients": recipients}
```

在 `workforce/assistant/api.py` 追加：

```python
from datetime import date
from pydantic import BaseModel, Field
from workforce.assistant import scenes


class BriefIn(BaseModel):
    team_id: str = Field(min_length=1, max_length=40)
    date: date


class HandoverIn(BriefIn):
    shift_id: str | None = Field(default=None, max_length=40)
    free_text: str = Field(default="", max_length=4000)


class NoticeIn(BaseModel):
    team_id: str = Field(min_length=1, max_length=40)
    tone: str = Field(default="concise", max_length=20)


@router.post("/brief")
async def generate_brief(body: BriefIn, session: SessionDep, identity: IdentityDep) -> dict:
    await require_team_manager(session, identity, body.team_id)
    return await scenes.brief(session, identity, body.team_id, body.date, build_gateway())


@router.post("/handover/draft")
async def generate_handover(body: HandoverIn, session: SessionDep, identity: IdentityDep) -> dict:
    await require_team_manager(session, identity, body.team_id)
    return await scenes.handover(
        session, identity, body.team_id, body.date, body.shift_id, body.free_text, build_gateway()
    )


@router.post("/notice/draft")
async def generate_notice(body: NoticeIn, session: SessionDep, identity: IdentityDep) -> dict:
    await require_team_manager(session, identity, body.team_id)
    return await scenes.notice(session, identity, body.team_id, body.tone, build_gateway())
```

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest workforce/tests/test_assistant_scenes.py -v`
Expected: 3 passed。

- [ ] **Step 5: 回归**

Run: `python -m pytest workforce/tests -q`
Expected: 全部通过。

- [ ] **Step 6: 提交**

```bash
git add workforce/assistant/scenes.py workforce/assistant/api.py workforce/tests/test_assistant_scenes.py
git commit -m "feat: add the assistant scene cards"
```

---

## Execution Handoff

计划 3 完成后，后端助手 API 完整可用。继续执行计划 4（前端、部署与验收）。

**执行方式建议：** Subagent-driven。原因：工具、循环、场景卡共享 `ToolResult`、`collect_facts`、`build_gateway` 等接口，逐任务复核能及时发现签名漂移。
