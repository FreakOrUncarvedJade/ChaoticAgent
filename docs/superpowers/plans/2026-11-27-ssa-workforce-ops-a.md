# Workforce 运营闭环 A 组实现计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为排班主管提供跨团队待办汇总、批量站内催确认、CSV/打印导出与员工个人日历订阅。

**Architecture:** 在独立 workforce 服务内新增 `operations_api`（只读汇总 + 提醒 + CSV）与 `calendar_api`（个人 token + 公开 ICS），只新增 `calendar_tokens` 表；前端新增「排班待办」页，并增强发布详情与员工端。所有能力复用现有团队权限、发布版本、确认、通知与审计。

**Tech Stack:** FastAPI + SQLAlchemy async + Pydantic v2；Vue 3 + Vite + Pinia + vue-router + Vitest；PostgreSQL（测试用 SQLite aiosqlite 内存库）。

**Spec:** `docs/superpowers/specs/2026-11-27-ssa-workforce-ops-a-design.md`

**阶段映射：** Task 1-3 = 汇总/提醒/待办页；Task 4 = CSV/打印；Task 5-6 = 日历订阅；Task 7 = 文档与全量验证。

## Global Constraints

- 用户可见文案用中文；代码、日志、commit message 用英文。
- TDD：每个任务先写失败测试，再实现，再跑通；一个任务一个 commit。
- fail-loud：不静默回退；时区非法返回 500 并记录 error。
- workforce 库只有 `create_all`，没有迁移工具：本计划只允许新增表，禁止给既有表加列。
- 权限：跨团队/不存在统一 404；员工访问待办汇总 403 `forbidden`。
- 不新增环境变量；不改变现有发布/确认语义。
- 后端默认测试离线（`pytest.ini` 已含 `-m "not llm"`），命令统一 `python -m pytest -q -W error`。
- 前端验收命令：`npm run test:unit`、`npm run build`（含 vue-tsc）。
- 所有新路由都必须注册进 `workforce/main.py`；所有新前端页面都必须挂进 `frontend/src/router.ts`。

## File Structure

**后端（新增）**
- `workforce/operations_api.py`：待办汇总、批量提醒、CSV 导出。
- `workforce/calendar_api.py`：个人日历 URL、重置、公开 ICS feed。
- `workforce/ics.py`：ICS 转义/折行/UTC 换算，纯函数。
- `workforce/tests/test_operations_api.py`：汇总 + 提醒 + CSV。
- `workforce/tests/test_calendar_api.py`：token、重置、feed。
- `workforce/tests/test_ics.py`：纯函数边界。

**后端（修改）**
- `workforce/models.py`：新增 `CalendarToken`。
- `workforce/main.py`：注册两个新 router。
- `workforce/tests/test_publications_api.py`：仅当需要复用 fixture 时引用，不改语义。

**前端（新增）**
- `frontend/src/views/workforce/OperationsPage.vue`：跨团队待办卡片页。
- `frontend/src/views/workforce/publicationGrid.ts`：「员工×日期」打印网格纯函数。
- `frontend/src/views/workforce/publicationGrid.test.ts`：网格单测。

**前端（修改）**
- `frontend/src/api/workforce.ts`：summary / remind / CSV URL / calendar API。
- `frontend/src/api/workforce.test.ts`：新 API 函数单测。
- `frontend/src/router.ts`：`/workforce/todos` 路由与员工重定向。
- `frontend/src/layouts/MainLayout.vue`：导航入口。
- `frontend/src/views/WorkforcePage.vue`：读取 `?team=&tab=` 查询参数。
- `frontend/src/views/workforce/PublicationsPanel.vue`：统计、提醒、CSV、打印。
- `frontend/src/views/EmployeePortalPage.vue`：日历订阅区块。
- `frontend/src/views/workforce/EmployeesPanel.vue`：重置日历链接。

**文档**
- `README.md`：待办、提醒、导出、日历说明。

## Review Focus

- **团队隔离**：manager 的 summary 只能包含被授权且启用的团队；employee 调 summary 必须 403，不能返回空列表。→ Task 1 测试。
- **提醒对象**：只能提醒本版本 `pending` 且有账号的员工；`confirmed/declined`、无 `user_id`、他队 ID 不得产生通知。→ Task 2 测试。
- **日历不泄露**：无效 token 404；feed 只含 token 对应员工本人的最新已发布班次，不含同事/确认状态/拒绝原因。→ Task 5、6 测试。
- **时间正确**：ICS 必须按团队时区换算成 UTC，夜班跨天正确；UTF-8 文本按字节折行且转义。→ Task 5、6 测试。
- **Excel 可读**：CSV 必须带 UTF-8 BOM、中文表头，含逗号/引号/换行的字段正确转义。→ Task 4 测试。

---

### Task 1: 待办汇总接口

**Files:**
- Create: `workforce/operations_api.py`
- Modify: `workforce/main.py:8-16`（import）、`workforce/main.py:32-38`（include_router）
- Test: `workforce/tests/test_operations_api.py`

**Interfaces:**
- Consumes: `Identity`/`get_identity`、`get_session`、`Team`/`TeamManager`/`Publication`/`Confirmation`、`_payload` 同构字段。
- Produces: `GET /workforce/api/operations/summary` → `{"items":[{"team_id","team_name","publication":{...}|null,"counts":{"pending","confirmed","declined","total"}}]}`；`router` 变量供 `main.py` 注册。

- [ ] **Step 1: 写失败测试**

```python
# workforce/tests/test_operations_api.py
from datetime import date

import httpx
import pytest
from httpx import ASGITransport

from workforce.auth import Identity, get_identity
from workforce.db import get_session as db_dep
from workforce.main import app
from workforce.models import Confirmation, Employee, Publication, Team, TeamManager


@pytest.fixture
async def client(session):
    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    app.dependency_overrides[get_identity] = lambda: Identity("usr_admin", "admin", True)
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


@pytest.fixture
def as_identity():
    def _apply(identity: Identity) -> None:
        app.dependency_overrides[get_identity] = lambda: identity

    return _apply


async def _seed(session):
    session.add(Team(id="t1", name="A店"))
    session.add(Team(id="t2", name="B店"))
    session.add(Team(id="t3", name="停用店", active=False))
    session.add(TeamManager(team_id="t1", user_id="u_mgr"))
    session.add(Publication(id="pub_t1", team_id="t1", session_id="s1", version=2,
                            period_start=date(2026, 12, 7), days=7, status="published",
                            result_hash="h1"))
    session.add(Publication(id="pub_t1_old", team_id="t1", session_id="s0", version=1,
                            period_start=date(2026, 12, 7), days=7, status="superseded",
                            result_hash="h0"))
    session.add(Publication(id="pub_t2", team_id="t2", session_id="s2", version=1,
                            period_start=date(2026, 12, 7), days=7, status="published",
                            result_hash="h2"))
    session.add(Employee(id="e1", team_id="t1", employee_no="E1", display_name="张三"))
    session.add(Employee(id="e2", team_id="t1", employee_no="E2", display_name="李四"))
    session.add(Employee(id="e3", team_id="t2", employee_no="E3", display_name="王五"))
    session.add(Employee(id="e4", team_id="t2", employee_no="E4", display_name="赵六"))
    for pub, emp, status in [
        ("pub_t1", "e1", "pending"),
        ("pub_t1", "e2", "confirmed"),
        ("pub_t2", "e3", "declined"),
        ("pub_t2", "e4", "declined"),
    ]:
        session.add(Confirmation(publication_id=pub, employee_id=emp, status=status))
    await session.commit()


async def test_manager_summary_only_managed_active_teams(client, session, as_identity):
    await _seed(session)
    as_identity(Identity("u_mgr", "mgr", False))
    resp = await client.get("/workforce/api/operations/summary")
    assert resp.status_code == 200
    body = resp.json()
    assert [item["team_id"] for item in body["items"]] == ["t1"]
    assert body["items"][0]["publication"]["version"] == 2
    assert body["items"][0]["counts"] == {
        "pending": 1, "confirmed": 1, "declined": 0, "total": 2
    }


async def test_admin_summary_sorted_by_action_needed(client, session):
    await _seed(session)
    resp = await client.get("/workforce/api/operations/summary")
    assert resp.status_code == 200
    assert [item["team_id"] for item in resp.json()["items"]] == ["t2", "t1"]


async def test_summary_employee_forbidden(client, session, as_identity):
    await _seed(session)
    as_identity(Identity("u_emp", "E9", False))
    resp = await client.get("/workforce/api/operations/summary")
    assert resp.status_code == 403


async def test_summary_without_publication_is_empty(client, session):
    session.add(Team(id="t9", name="新店"))
    await session.commit()
    resp = await client.get("/workforce/api/operations/summary")
    assert resp.status_code == 200
    item = resp.json()["items"][0]
    assert item["publication"] is None
    assert item["counts"] == {"pending": 0, "confirmed": 0, "declined": 0, "total": 0}


async def test_summary_ignores_superseded(client, session):
    await _seed(session)
    session.add(Confirmation(publication_id="pub_t1_old", employee_id="e1", status="pending"))
    await session.commit()
    resp = await client.get("/workforce/api/operations/summary")
    t1 = next(item for item in resp.json()["items"] if item["team_id"] == "t1")
    assert t1["counts"]["total"] == 2
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest workforce/tests/test_operations_api.py -q`

Expected: FAIL（404，因为路由不存在）。

- [ ] **Step 3: 最小实现**

```python
# workforce/operations_api.py
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from workforce.auth import Identity, get_identity
from workforce.db import get_session
from workforce.models import Confirmation, Publication, Team, TeamManager

router = APIRouter(prefix="/workforce/api", tags=["workforce-operations"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
IdentityDep = Annotated[Identity, Depends(get_identity)]


def _publication_payload(row: Publication | None) -> dict | None:
    if row is None:
        return None
    return {
        "id": row.id,
        "version": row.version,
        "period_start": row.period_start.isoformat(),
        "days": row.days,
        "status": row.status,
        "published_at": row.published_at.isoformat() if row.published_at else None,
    }


@router.get("/operations/summary")
async def operations_summary(session: SessionDep, identity: IdentityDep) -> dict:
    if identity.is_admin:
        teams = (
            await session.scalars(
                select(Team).where(Team.active.is_(True)).order_by(Team.name)
            )
        ).all()
    else:
        managed_ids = (
            await session.scalars(
                select(TeamManager.team_id).where(TeamManager.user_id == identity.user_id)
            )
        ).all()
        if not managed_ids:
            raise HTTPException(status_code=403, detail="forbidden")
        teams = (
            await session.scalars(
                select(Team)
                .where(Team.id.in_(managed_ids), Team.active.is_(True))
                .order_by(Team.name)
            )
        ).all()

    items: list[dict] = []
    for team in teams:
        publication = await session.scalar(
            select(Publication)
            .where(Publication.team_id == team.id, Publication.status == "published")
            .order_by(Publication.published_at.desc(), Publication.version.desc())
            .limit(1)
        )
        counts = {"pending": 0, "confirmed": 0, "declined": 0, "total": 0}
        if publication is not None:
            rows = (
                await session.execute(
                    select(Confirmation.status, func.count())
                    .where(Confirmation.publication_id == publication.id)
                    .group_by(Confirmation.status)
                )
            ).all()
            total = 0
            for status, count in rows:
                if status in counts:
                    counts[status] = int(count)
                    total += int(count)
            counts["total"] = total
        items.append(
            {
                "team_id": team.id,
                "team_name": team.name,
                "publication": _publication_payload(publication),
                "counts": counts,
            }
        )

    items.sort(
        key=lambda item: (
            -(item["counts"]["pending"] + item["counts"]["declined"]),
            item["team_name"],
        )
    )
    return {"items": items}
```

在 `workforce/main.py` 的 import 与 `include_router` 中登记：

```python
from workforce import (
    availability_api,
    employees_api,
    internal_api,
    me_api,
    notifications_api,
    operations_api,
    publications_api,
    teams_api,
)
app.include_router(operations_api.router)
```

（`calendar_api` 在 Task 5 创建时再加入 import 和 `include_router`。）

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest workforce/tests/test_operations_api.py -q -W error`

Expected: 5 passed。

- [ ] **Step 5: 提交**

```bash
git add workforce/operations_api.py workforce/main.py workforce/tests/test_operations_api.py
git commit -m "feat(workforce): add operations summary endpoint"
```

---
### Task 2: 批量提醒接口 + 审计

**Files:**
- Modify: `workforce/operations_api.py`
- Test: `workforce/tests/test_operations_api.py`

**Interfaces:**
- Consumes: Task 1 的 `router`、`require_team_manager`、`Employee`、`Notification`、`record_audit`。
- Produces: `POST /workforce/api/publications/{publication_id}/reminders` → `{"reminded": int, "skipped_no_account": int, "message": str}`。

- [ ] **Step 1: 写失败测试**

在 `workforce/tests/test_operations_api.py` 顶部补 import：

```python
from workforce.models import (
    AuditLog,
    Confirmation,
    Employee,
    Notification,
    Publication,
    Team,
    TeamManager,
)
```

并把 `_seed` 中两个员工补上账号：

```python
    session.add(Employee(id="e1", user_id="u1", team_id="t1", employee_no="E1", display_name="张三"))
    session.add(Employee(id="e2", user_id="u2", team_id="t1", employee_no="E2", display_name="李四"))
```

追加测试：

```python
async def test_remind_default_pending_only(client, session, as_identity):
    await _seed(session)
    as_identity(Identity("u_mgr", "mgr", False))
    resp = await client.post(
        "/workforce/api/publications/pub_t1/reminders", json={}
    )
    assert resp.status_code == 200
    assert resp.json()["reminded"] == 1
    assert resp.json()["skipped_no_account"] == 0
    assert "A店" in resp.json()["message"]
    notes = (await session.scalars(select(Notification).where(Notification.type == "reminder"))).all()
    assert [note.user_id for note in notes] == ["u1"]
    audits = (await session.scalars(select(AuditLog))).all()
    assert [(row.action, row.entity_id) for row in audits] == [("publication.remind", "pub_t1")]


async def test_remind_skips_employee_without_account(client, session, as_identity):
    await _seed(session)
    employee = await session.get(Employee, "e1")
    employee.user_id = None
    await session.commit()
    as_identity(Identity("u_mgr", "mgr", False))
    resp = await client.post("/workforce/api/publications/pub_t1/reminders", json={})
    assert resp.status_code == 200
    assert resp.json()["reminded"] == 0
    assert resp.json()["skipped_no_account"] == 1


async def test_remind_with_explicit_ids_and_repeat(client, session, as_identity):
    await _seed(session)
    as_identity(Identity("u_mgr", "mgr", False))
    first = await client.post(
        "/workforce/api/publications/pub_t1/reminders",
        json={"employee_ids": ["e1", "e2", "e_other"]},
    )
    second = await client.post(
        "/workforce/api/publications/pub_t1/reminders",
        json={"employee_ids": ["e1"]},
    )
    assert first.json()["reminded"] == 1
    assert second.json()["reminded"] == 1
    notes = (await session.scalars(select(Notification).where(Notification.type == "reminder"))).all()
    assert len(notes) == 2


async def test_remind_other_team_is_404(client, session, as_identity):
    await _seed(session)
    as_identity(Identity("u_mgr", "mgr", False))
    resp = await client.post("/workforce/api/publications/pub_t2/reminders", json={})
    assert resp.status_code == 404
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest workforce/tests/test_operations_api.py -q`

Expected: FAIL（reminders 路由 404）。

- [ ] **Step 3: 最小实现**

在 `workforce/operations_api.py` 补 import 与代码：

```python
from pydantic import BaseModel, Field

from common.ids import new_id
from workforce.audit import record_audit
from workforce.auth import Identity, get_identity, require_team_manager
from workforce.models import Confirmation, Employee, Notification, Publication, Team, TeamManager

class ReminderIn(BaseModel):
    employee_ids: list[str] | None = Field(default=None, max_length=500)


@router.post("/publications/{publication_id}/reminders")
async def remind_pending(
    publication_id: str,
    body: ReminderIn,
    session: SessionDep,
    identity: IdentityDep,
) -> dict:
    publication = await session.get(Publication, publication_id)
    if publication is None:
        raise HTTPException(status_code=404, detail="not_found")
    await require_team_manager(session, identity, publication.team_id)
    if publication.status != "published":
        raise HTTPException(status_code=409, detail="publication_superseded")

    pending = (
        await session.scalars(
            select(Confirmation).where(
                Confirmation.publication_id == publication_id,
                Confirmation.status == "pending",
            )
        )
    ).all()
    target_ids = {row.employee_id for row in pending}
    if body.employee_ids is not None:
        target_ids &= set(body.employee_ids)

    employees = (
        {
            row.id: row
            for row in (
                await session.scalars(
                    select(Employee).where(
                        Employee.id.in_(target_ids),
                        Employee.team_id == publication.team_id,
                    )
                )
            ).all()
        }
        if target_ids
        else {}
    )
    reminded = 0
    skipped_no_account = 0
    for employee_id in sorted(target_ids):
        employee = employees.get(employee_id)
        if employee is None:
            continue
        if not employee.user_id:
            skipped_no_account += 1
            continue
        session.add(
            Notification(
                id=new_id("ntf_"),
                user_id=employee.user_id,
                type="reminder",
                title="请确认班表",
                body=(
                    f"{publication.period_start.isoformat()} 起 {publication.days} 天"
                    "班表尚未确认，请尽快确认。"
                ),
                link="/me",
            )
        )
        reminded += 1

    team = await session.get(Team, publication.team_id)
    team_name = team.name if team is not None else publication.team_id
    message = (
        f"【班表提醒】{team_name} {publication.period_start.isoformat()} 起 "
        f"{publication.days} 天班表尚未确认，请尽快在「我的班表」确认。"
    )
    record_audit(
        session,
        actor_user_id=identity.user_id,
        action="publication.remind",
        entity="publication",
        entity_id=publication_id,
        detail={
            "publication_id": publication_id,
            "team_id": publication.team_id,
            "reminded": reminded,
            "skipped_no_account": skipped_no_account,
        },
    )
    await session.commit()
    return {
        "reminded": reminded,
        "skipped_no_account": skipped_no_account,
        "message": message,
    }
```

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest workforce/tests/test_operations_api.py -q -W error`

Expected: 9 passed。

- [ ] **Step 5: 提交**

```bash
git add workforce/operations_api.py workforce/tests/test_operations_api.py
git commit -m "feat(workforce): add bulk confirmation reminders with audit"
```

---

### Task 3: 待办页、导航与发布详情提醒 UI

**Files:**
- Create: `frontend/src/views/workforce/OperationsPage.vue`
- Modify: `frontend/src/api/workforce.ts`、`frontend/src/api/workforce.test.ts`、`frontend/src/router.ts`、`frontend/src/layouts/MainLayout.vue`、`frontend/src/views/WorkforcePage.vue`、`frontend/src/views/workforce/PublicationsPanel.vue`

**Interfaces:**
- Consumes: Task 1/2 的 summary 与 reminders 接口。
- Produces: `getOperationsSummary()`、`sendReminders(publicationId, employeeIds?)`；路由 `workforce-todos`；`/workforce?team=<id>&tab=publications` 生效。

- [ ] **Step 1: 写失败测试**

在 `frontend/src/api/workforce.test.ts` 追加：

```ts
import {
  getOperationsSummary,
  sendReminders,
} from "./workforce";

describe("workforce operations endpoints", () => {
  afterEach(() => vi.unstubAllGlobals());

  function stub(payload: unknown) {
    const fetchMock = vi.fn(
      async (_url: RequestInfo | URL, _init?: RequestInit) =>
        new Response(JSON.stringify(payload), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
    );
    vi.stubGlobal("fetch", fetchMock);
    return fetchMock;
  }

  it("loads the operations summary", async () => {
    const fetchMock = stub({ items: [] });
    await getOperationsSummary();
    expect(fetchMock.mock.calls[0][0]).toBe("/workforce-api/operations/summary");
  });

  it("sends reminders with explicit ids", async () => {
    const fetchMock = stub({ reminded: 1, skipped_no_account: 0, message: "x" });
    await sendReminders("pub_1", ["emp_1"]);
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/workforce-api/publications/pub_1/reminders");
    expect(init?.method).toBe("POST");
    expect(JSON.parse(String(init?.body))).toEqual({ employee_ids: ["emp_1"] });
  });
});
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd frontend; npm run test:unit -- workforce`

Expected: FAIL（找不到导出）。

- [ ] **Step 3: 实现 API 函数**

在 `frontend/src/api/workforce.ts` 末尾追加：

```ts
export interface OperationsSummaryItem {
  team_id: string;
  team_name: string;
  publication: Publication | null;
  counts: { pending: number; confirmed: number; declined: number; total: number };
}

export function getOperationsSummary() {
  return request<{ items: OperationsSummaryItem[] }>("/operations/summary");
}

export function sendReminders(publicationId: string, employeeIds?: string[]) {
  return request<{ reminded: number; skipped_no_account: number; message: string }>(
    `/publications/${encodeURIComponent(publicationId)}/reminders`,
    {
      method: "POST",
      body: JSON.stringify(employeeIds ? { employee_ids: employeeIds } : {}),
    },
  );
}
```

- [ ] **Step 4: 新增待办页**

```vue
<!-- frontend/src/views/workforce/OperationsPage.vue -->
<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import * as api from "../../api/workforce";

const items = ref<api.OperationsSummaryItem[]>([]);
const loading = ref(false);
const error = ref("");

const hasAction = computed(() => items.value.some((item) => item.counts.pending + item.counts.declined > 0));

async function load(): Promise<void> {
  loading.value = true;
  error.value = "";
  try {
    items.value = (await api.getOperationsSummary()).items;
  } catch (e) {
    items.value = [];
    error.value = e instanceof Error ? e.message : "加载失败";
  } finally {
    loading.value = false;
  }
}

onMounted(load);
</script>

<template>
  <section class="todos">
    <header class="head">
      <div>
        <h2>排班待办</h2>
        <p class="hint">按团队汇总最新一期班表的确认情况；待确认/已拒绝优先。</p>
      </div>
      <button type="button" class="btn" :disabled="loading" @click="load">
        {{ loading ? "刷新中…" : "刷新" }}
      </button>
    </header>

    <p v-if="error" class="form-error" role="alert">{{ error }}</p>
    <p v-if="loading" class="hint">加载中…</p>
    <p v-else-if="!items.length && !error" class="hint">
      暂无团队。请先到「团队排班」创建团队并发布班表。
    </p>
    <p v-else-if="!hasAction && !error" class="hint">所有团队都已处理完，暂无待办。</p>

    <div v-if="items.length" class="cards">
      <article
        v-for="item in items"
        :key="item.team_id"
        class="card todo-card"
        :class="{ urgent: item.counts.pending + item.counts.declined > 0 }"
      >
        <h3>{{ item.team_name }}</h3>
        <p v-if="!item.publication" class="hint">暂无已发布班表</p>
        <template v-else>
          <p class="hint">
            v{{ item.publication.version }} · {{ item.publication.period_start }} 起
            {{ item.publication.days }} 天
          </p>
          <p class="counts">
            <span class="pending">待确认 {{ item.counts.pending }}</span>
            <span class="declined">已拒绝 {{ item.counts.declined }}</span>
            <span class="confirmed">已确认 {{ item.counts.confirmed }}</span>
          </p>
        </template>
        <router-link
          class="btn btn-primary"
          :to="{ path: '/workforce', query: { team: item.team_id, tab: 'publications' } }"
        >
          查看并处理
        </router-link>
      </article>
    </div>
  </section>
</template>

<style scoped>
.todos { display: flex; flex-direction: column; gap: 14px; }
.head { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; }
.head h2 { margin: 0 0 4px; font-size: 18px; }
.cards { display: grid; grid-template-columns: repeat(auto-fill, minmax(260px, 1fr)); gap: 12px; }
.todo-card { display: flex; flex-direction: column; gap: 10px; }
.todo-card.urgent { border-color: #f59e0b; }
.todo-card h3 { margin: 0; font-size: 16px; }
.counts { display: flex; flex-wrap: wrap; gap: 10px; font-size: 13px; margin: 0; }
.counts .pending { color: #b45309; }
.counts .declined { color: #b91c1c; }
.counts .confirmed { color: #15803d; }
</style>
```

- [ ] **Step 5: 接路由与导航**

`frontend/src/router.ts`：

```ts
import OperationsPage from "./views/workforce/OperationsPage.vue";
// children 中新增：
{ path: "workforce/todos", name: "workforce-todos", component: OperationsPage },
// beforeEach 中 `if (wf.loaded) { ... }` 内新增（与现有 me/workforce 重定向放在一起）：
if (to.name === "workforce-todos" && wf.role === "employee") return { name: "me" };
```

`frontend/src/layouts/MainLayout.vue` 在「团队排班」后新增：

```vue
<router-link
  v-if="wf.role !== 'employee'"
  to="/workforce/todos"
  class="nav-item"
  :class="{ active: route.name === 'workforce-todos' }"
>
  排班待办
</router-link>
```

- [ ] **Step 6: 支持查询参数**

在 `frontend/src/views/WorkforcePage.vue`：

```ts
import { computed, onMounted, ref } from "vue";
import { useRoute } from "vue-router";

const route = useRoute();
const VALID_TABS: Tab[] = ["teams", "employees", "availability", "publications"];

async function init(): Promise<void> {
  await refreshTeams();
  const team = typeof route.query.team === "string" ? route.query.team : "";
  if (team && teams.value.some((row) => row.id === team)) {
    activeTeamId.value = team;
    await refreshEmployees();
  }
  const requested = typeof route.query.tab === "string" ? route.query.tab : "";
  if (VALID_TABS.includes(requested as Tab)) tab.value = requested as Tab;
}

onMounted(init);
```

删除原来的 `onMounted(refreshTeams);`。

- [ ] **Step 7: 发布详情统计与提醒按钮**

在 `frontend/src/views/workforce/PublicationsPanel.vue` 的 script 中补：

```ts
const counts = computed(() => {
  const base = { pending: 0, confirmed: 0, declined: 0 };
  for (const row of detail.value?.confirmations ?? []) {
    if (row.status in base) base[row.status] += 1;
  }
  return base;
});
const reminding = ref(false);
const reminderMessage = ref("");
const skippedNoAccount = ref(0);

async function remind(): Promise<void> {
  if (!detail.value || reminding.value || !counts.value.pending) return;
  if (!window.confirm(`给 ${counts.value.pending} 位未确认员工发送站内提醒？`)) return;
  reminding.value = true;
  reminderMessage.value = "";
  try {
    const data = await api.sendReminders(detail.value.id);
    reminderMessage.value = data.message;
    skippedNoAccount.value = data.skipped_no_account;
  } catch (e) {
    error.value = message(e);
  } finally {
    reminding.value = false;
  }
}

async function copyReminder(): Promise<void> {
  await navigator.clipboard.writeText(reminderMessage.value);
}
```

模板中，在周期提示后加：

```vue
<p class="hint">
  待确认 {{ counts.pending }} · 已确认 {{ counts.confirmed }} · 已拒绝 {{ counts.declined }}
</p>
<div class="actions">
  <button type="button" class="btn" :disabled="reminding || !counts.pending" @click="remind">
    {{ reminding ? "发送中…" : `提醒未确认 (${counts.pending})` }}
  </button>
</div>
<div v-if="reminderMessage" class="reminder-box">
  <textarea class="input" rows="3" readonly :value="reminderMessage" />
  <button type="button" class="btn" @click="copyReminder">复制文案</button>
  <p v-if="skippedNoAccount" class="hint">
    另有 {{ skippedNoAccount }} 人未开通账号，未发送站内提醒。
  </p>
</div>
```

样式补：

```css
.actions { display: flex; gap: 8px; }
.reminder-box { display: flex; flex-direction: column; gap: 6px; padding: 10px; border: 1px dashed var(--border); border-radius: 8px; }
```

- [ ] **Step 8: 运行测试与构建**

Run: `cd frontend; npm run test:unit -- workforce; npm run build`

Expected: 新 API 用例通过，构建成功。

- [ ] **Step 9: 提交**

```bash
git add frontend/src/api/workforce.ts frontend/src/api/workforce.test.ts frontend/src/router.ts frontend/src/layouts/MainLayout.vue frontend/src/views/WorkforcePage.vue frontend/src/views/workforce/OperationsPage.vue frontend/src/views/workforce/PublicationsPanel.vue
git commit -m "feat(frontend): add workforce operations page and reminders"
```

---
### Task 4: CSV 导出与打印网格

**Files:**
- Modify: `workforce/operations_api.py`
- Create: `frontend/src/views/workforce/publicationGrid.ts`、`frontend/src/views/workforce/publicationGrid.test.ts`
- Modify: `frontend/src/api/workforce.ts`、`frontend/src/views/workforce/PublicationsPanel.vue`、`frontend/src/layouts/MainLayout.vue`
- Test: `workforce/tests/test_operations_api.py`

**Interfaces:**
- Produces: `GET /workforce/api/publications/{id}/export.csv`；`publicationCsvUrl(publicationId)`；`buildPrintGrid(detail): PrintGrid`。

- [ ] **Step 1: 写 CSV 失败测试**

在 `workforce/tests/test_operations_api.py` 补 import：

```python
from datetime import date

from workforce.models import Assignment
```

追加：

```python
async def _seed_assignments(session):
    session.add(Assignment(id="a1", publication_id="pub_t1", employee_id="e1",
                           date=date(2026, 12, 7), shift_id="morning", start_time="08:00", end_time="16:00"))
    session.add(Assignment(id="a2", publication_id="pub_t1", employee_id="e2",
                           date=date(2026, 12, 7), shift_id="evening", start_time="16:00", end_time="00:00"))
    employee = await session.get(Employee, "e2")
    employee.display_name = '李四,"测试"'
    confirmation = await session.get(Confirmation, {"publication_id": "pub_t1", "employee_id": "e2"})
    confirmation.status = "declined"
    confirmation.reason = "时间冲突, 需要换班"
    await session.commit()


async def test_csv_has_bom_headers_and_rows(client, session, as_identity):
    await _seed(session)
    await _seed_assignments(session)
    as_identity(Identity("u_mgr", "mgr", False))
    resp = await client.get("/workforce/api/publications/pub_t1/export.csv")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/csv")
    assert "attachment" in resp.headers["content-disposition"]
    assert resp.content.startswith(b"\xef\xbb\xbf")
    lines = resp.text.lstrip("\ufeff").splitlines()
    assert lines[0] == "员工工号,员工姓名,日期,班次,开始时间,结束时间,确认状态,拒绝原因"
    assert lines[1].startswith("E1,张三,2026-12-07,morning,08:00,16:00,待确认")
    assert '"李四,""测试"""' in lines[2]
    assert '"时间冲突, 需要换班"' in lines[2]


async def test_csv_other_team_is_404(client, session, as_identity):
    await _seed(session)
    as_identity(Identity("u_mgr", "mgr", False))
    resp = await client.get("/workforce/api/publications/pub_t2/export.csv")
    assert resp.status_code == 404
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest workforce/tests/test_operations_api.py -q`

Expected: FAIL（CSV 路由 404）。

- [ ] **Step 3: 实现 CSV**

在 `workforce/operations_api.py` 补 import：

```python
from fastapi.responses import Response

from workforce.models import Assignment
```

追加：

```python
def _csv_cell(value: str) -> str:
    text = value.replace("\r\n", "\n").replace("\r", "\n")
    if any(ch in text for ch in [",", '"', "\n"]):
        return '"' + text.replace('"', '""') + '"'
    return text


@router.get("/publications/{publication_id}/export.csv")
async def export_csv(
    publication_id: str, session: SessionDep, identity: IdentityDep
) -> Response:
    publication = await session.get(Publication, publication_id)
    if publication is None:
        raise HTTPException(status_code=404, detail="not_found")
    await require_team_manager(session, identity, publication.team_id)

    assignments = (
        await session.scalars(
            select(Assignment).where(Assignment.publication_id == publication_id)
        )
    ).all()
    employees = {
        row.id: row
        for row in (
            await session.scalars(
                select(Employee).where(
                    Employee.id.in_({item.employee_id for item in assignments})
                )
            )
        ).all()
    }
    assignments = sorted(
        assignments,
        key=lambda item: (
            item.date,
            employees[item.employee_id].employee_no if item.employee_id in employees else "",
        ),
    )
    confirmations = {
        row.employee_id: row
        for row in (
            await session.scalars(
                select(Confirmation).where(Confirmation.publication_id == publication_id)
            )
        ).all()
    }
    status_labels = {"pending": "待确认", "confirmed": "已确认", "declined": "已拒绝"}
    header = "员工工号,员工姓名,日期,班次,开始时间,结束时间,确认状态,拒绝原因"
    lines = [header]
    for item in assignments:
        employee = employees.get(item.employee_id)
        confirmation = confirmations.get(item.employee_id)
        lines.append(
            ",".join(
                _csv_cell(value)
                for value in [
                    employee.employee_no if employee else "",
                    employee.display_name if employee else "",
                    item.date.isoformat(),
                    item.shift_id,
                    item.start_time,
                    item.end_time,
                    status_labels.get(confirmation.status, "")
                    if confirmation
                    else "待确认",
                    confirmation.reason if confirmation else "",
                ]
            )
        )
    content = "\ufeff" + "\r\n".join(lines) + "\r\n"
    return Response(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="schedule-{publication_id}.csv"'
        },
    )
```

- [ ] **Step 4: 运行 CSV 测试**

Run: `python -m pytest workforce/tests/test_operations_api.py -q -W error`

Expected: 11 passed。

- [ ] **Step 5: 写打印网格失败测试**

```ts
// frontend/src/views/workforce/publicationGrid.test.ts
import { describe, expect, it } from "vitest";
import { buildPrintGrid } from "./publicationGrid";
import type { PublicationDetail } from "../../api/workforce";

const detail: PublicationDetail = {
  id: "pub_1",
  team_id: "t1",
  session_id: "s1",
  version: 1,
  period_start: "2026-12-07",
  days: 3,
  status: "published",
  published_at: null,
  confirmations: [],
  assignments: [
    { id: "a1", employee_id: "e1", employee_no: "E1", employee_name: "张三",
      date: "2026-12-07", shift_id: "morning", start_time: "08:00", end_time: "16:00" },
    { id: "a2", employee_id: "e1", employee_no: "E1", employee_name: "张三",
      date: "2026-12-07", shift_id: "evening", start_time: "16:00", end_time: "00:00" },
    { id: "a3", employee_id: "e2", employee_no: "E2", employee_name: "李四",
      date: "2026-12-09", shift_id: "morning", start_time: "08:00", end_time: "16:00" },
  ],
};

describe("buildPrintGrid", () => {
  it("builds dates and multi-shift cells", () => {
    const grid = buildPrintGrid(detail);
    expect(grid.dates).toEqual(["2026-12-07", "2026-12-08", "2026-12-09"]);
    expect(grid.employees.map((row) => row.name)).toEqual(["李四", "张三"]);
    expect(grid.cells.e1["2026-12-07"]).toEqual([
      "morning 08:00-16:00",
      "evening 16:00-00:00",
    ]);
    expect(grid.cells.e1["2026-12-08"]).toBeUndefined();
  });
});
```

Run: `cd frontend; npm run test:unit -- publicationGrid`

Expected: FAIL（模块不存在）。

- [ ] **Step 6: 实现打印网格**

```ts
// frontend/src/views/workforce/publicationGrid.ts
import type { PublicationDetail } from "../../api/workforce";

export interface PrintGrid {
  employees: { id: string; name: string }[];
  dates: string[];
  cells: Record<string, Record<string, string[]>>;
}

export function addDays(iso: string, offset: number): string {
  const [year, month, day] = iso.split("-").map(Number);
  return new Date(Date.UTC(year, month - 1, day + offset)).toISOString().slice(0, 10);
}

export function buildPrintGrid(detail: PublicationDetail): PrintGrid {
  const names = new Map<string, string>();
  const cells: Record<string, Record<string, string[]>> = {};
  for (const item of detail.assignments) {
    names.set(
      item.employee_id,
      item.employee_name || item.employee_no || item.employee_id,
    );
    cells[item.employee_id] ??= {};
    (cells[item.employee_id][item.date] ??= []).push(
      `${item.shift_id} ${item.start_time}-${item.end_time}`,
    );
  }
  const employees = [...names.entries()]
    .map(([id, name]) => ({ id, name }))
    .sort((a, b) => a.name.localeCompare(b.name, "zh-CN"));
  const dates = Array.from({ length: detail.days }, (_, index) =>
    addDays(detail.period_start, index),
  );
  return { employees, dates, cells };
}
```

- [ ] **Step 7: 接 CSV 与打印 UI**

`frontend/src/api/workforce.ts` 追加：

```ts
export function publicationCsvUrl(publicationId: string) {
  return `${BASE}/publications/${encodeURIComponent(publicationId)}/export.csv`;
}
```

`PublicationsPanel.vue` script 追加：

```ts
import { buildPrintGrid } from "./publicationGrid";

const grid = computed(() => (detail.value ? buildPrintGrid(detail.value) : null));

function printPage(): void {
  window.print();
}
```

把 Task 3 加入的 `.actions` 容器整体替换为：

```vue
<div class="actions">
  <button type="button" class="btn" :disabled="reminding || !counts.pending" @click="remind">
    {{ reminding ? "发送中…" : `提醒未确认 (${counts.pending})` }}
  </button>
  <a class="btn" :href="api.publicationCsvUrl(detail.id)" download>导出 CSV</a>
  <button type="button" class="btn" @click="printPage">打印</button>
</div>
```

在 `</section>` 前加打印区：

```vue
<div v-if="grid" class="print-area">
  <h3>{{ detail?.period_start }} 起 {{ detail?.days }} 天班表</h3>
  <table>
    <thead>
      <tr>
        <th>员工</th>
        <th v-for="date in grid.dates" :key="date">{{ date.slice(5) }}</th>
      </tr>
    </thead>
    <tbody>
      <tr v-for="employee in grid.employees" :key="employee.id">
        <td>{{ employee.name }}</td>
        <td v-for="date in grid.dates" :key="date">
          <span v-for="cell in grid.cells[employee.id]?.[date] ?? []" :key="cell">
            {{ cell }}<br />
          </span>
        </td>
      </tr>
    </tbody>
  </table>
</div>
```

样式补：

```css
.print-area { display: none; }
@media print {
  .head, .actions, .reminder-box, .table-wrap, .removed { display: none !important; }
  .print-area { display: block; }
  .print-area table { width: 100%; border-collapse: collapse; font-size: 11px; }
  .print-area th, .print-area td { border: 1px solid #999; padding: 4px; }
  @page { size: A4 landscape; margin: 10mm; }
}
```

`MainLayout.vue` 样式补：

```css
@media print {
  .topbar { display: none !important; }
  .content { max-width: none; padding: 0; }
}
```

`WorkforcePage.vue` 样式补（隐藏页面标题、标签与团队选择器）：

```css
@media print {
  .head, .tabs, .team-bar { display: none !important; }
  .workforce { gap: 0; }
}
```

- [ ] **Step 8: 运行前端测试与构建**

Run: `cd frontend; npm run test:unit; npm run build`

Expected: 全部通过。

- [ ] **Step 9: 提交**

```bash
git add workforce/operations_api.py workforce/tests/test_operations_api.py frontend/src/api/workforce.ts frontend/src/views/workforce/publicationGrid.ts frontend/src/views/workforce/publicationGrid.test.ts frontend/src/views/workforce/PublicationsPanel.vue frontend/src/layouts/MainLayout.vue
git commit -m "feat: export publication CSV and print grid"
```

---

### Task 5: 日历 token、个人 URL 与重置

**Files:**
- Modify: `workforce/models.py:123-133`（末尾新增表）、`workforce/main.py`（注册 router）
- Create: `workforce/calendar_api.py`、`workforce/tests/test_calendar_api.py`
- Test: `workforce/tests/test_calendar_api.py`

**Interfaces:**
- Produces: `CalendarToken` 模型；`GET /workforce/api/me/calendar`；`POST /workforce/api/employees/{id}/calendar-token/reset`。

- [ ] **Step 1: 写失败测试**

```python
# workforce/tests/test_calendar_api.py
from datetime import date

import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy import select

from workforce.auth import Identity, get_identity
from workforce.db import get_session as db_dep
from workforce.main import app
from workforce.models import CalendarToken, Employee, Team, TeamManager


@pytest.fixture
async def client(session):
    async def dep():
        yield session

    app.dependency_overrides[db_dep] = dep
    app.dependency_overrides[get_identity] = lambda: Identity("usr_admin", "admin", True)
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


@pytest.fixture
def as_identity():
    def _apply(identity: Identity) -> None:
        app.dependency_overrides[get_identity] = lambda: identity

    return _apply


async def _seed(session):
    session.add(Team(id="t1", name="A店"))
    session.add(Employee(id="e1", user_id="u1", team_id="t1", employee_no="E1", display_name="张三"))
    session.add(TeamManager(team_id="t1", user_id="u_mgr"))
    await session.commit()


async def test_employee_calendar_url_is_created_once(client, session, as_identity):
    await _seed(session)
    as_identity(Identity("u1", "E1", False))
    first = await client.get("/workforce/api/me/calendar")
    second = await client.get("/workforce/api/me/calendar")
    assert first.status_code == 200
    assert first.json()["url"].startswith("/workforce-api/calendar/")
    assert first.json()["url"] == second.json()["url"]
    assert len((await session.scalars(select(CalendarToken))).all()) == 1


async def test_calendar_requires_employee(client, session, as_identity):
    await _seed(session)
    as_identity(Identity("u_mgr", "mgr", False))
    assert (await client.get("/workforce/api/me/calendar")).status_code == 404


async def test_reset_invalidates_old_token(client, session, as_identity):
    await _seed(session)
    as_identity(Identity("u1", "E1", False))
    old = (await client.get("/workforce/api/me/calendar")).json()["url"]
    old_token = old.rsplit("/", 1)[-1].removesuffix(".ics")
    as_identity(Identity("u_mgr", "mgr", False))
    reset = await client.post("/workforce/api/employees/e1/calendar-token/reset")
    assert reset.status_code == 200
    assert reset.json()["url"] != old
    row = await session.get(CalendarToken, "e1")
    assert row.token != old_token


async def test_reset_other_team_is_404(client, session, as_identity):
    await _seed(session)
    as_identity(Identity("u_other", "other", False))
    assert (
        await client.post("/workforce/api/employees/e1/calendar-token/reset")
    ).status_code == 404
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest workforce/tests/test_calendar_api.py -q`

Expected: FAIL（`CalendarToken` 不存在 / 路由 404）。

- [ ] **Step 3: 新增模型与路由**

`workforce/models.py` 末尾追加：

```python
class CalendarToken(Base):
    __tablename__ = "calendar_tokens"

    employee_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    token: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
```

`workforce/calendar_api.py`：

```python
import secrets
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from workforce.audit import record_audit
from workforce.auth import Identity, employee_for_user, get_identity, require_team_manager
from workforce.db import get_session
from workforce.models import CalendarToken, Employee

router = APIRouter(prefix="/workforce/api", tags=["workforce-calendar"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
IdentityDep = Annotated[Identity, Depends(get_identity)]


def _url(token: str) -> str:
    return f"/workforce-api/calendar/{token}.ics"


async def _token_for(session: AsyncSession, employee_id: str) -> CalendarToken:
    row = await session.get(CalendarToken, employee_id)
    if row is None:
        row = CalendarToken(employee_id=employee_id, token=secrets.token_urlsafe(32))
        session.add(row)
    return row


@router.get("/me/calendar")
async def my_calendar(session: SessionDep, identity: IdentityDep) -> dict:
    employee = await employee_for_user(session, identity.user_id)
    if employee is None:
        raise HTTPException(status_code=404, detail="not_found")
    row = await _token_for(session, employee.id)
    await session.commit()
    return {"url": _url(row.token)}


@router.post("/employees/{employee_id}/calendar-token/reset")
async def reset_calendar(
    employee_id: str, session: SessionDep, identity: IdentityDep
) -> dict:
    employee = await session.get(Employee, employee_id)
    if employee is None:
        raise HTTPException(status_code=404, detail="not_found")
    await require_team_manager(session, identity, employee.team_id)
    row = await session.get(CalendarToken, employee_id)
    token = secrets.token_urlsafe(32)
    if row is None:
        session.add(CalendarToken(employee_id=employee_id, token=token))
    else:
        row.token = token
    record_audit(
        session,
        actor_user_id=identity.user_id,
        action="employee.calendar_reset",
        entity="employee",
        entity_id=employee_id,
        detail={"employee_id": employee_id, "team_id": employee.team_id},
    )
    await session.commit()
    return {"url": _url(token)}
```

`workforce/main.py` 注册：

```python
from workforce import (
    availability_api,
    calendar_api,
    employees_api,
    internal_api,
    me_api,
    notifications_api,
    operations_api,
    publications_api,
    teams_api,
)
app.include_router(calendar_api.router)
```

（`new_id` 在本任务未使用可删除；若 ruff 提示未使用，只保留实际用到的 import。）

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest workforce/tests/test_calendar_api.py -q -W error`

Expected: 4 passed。

- [ ] **Step 5: 提交**

```bash
git add workforce/models.py workforce/main.py workforce/calendar_api.py workforce/tests/test_calendar_api.py
git commit -m "feat(workforce): add per-employee calendar tokens"
```

---
### Task 6: 公开 ICS feed 与日历前端

**Files:**
- Create: `workforce/ics.py`、`workforce/tests/test_ics.py`
- Modify: `workforce/calendar_api.py`
- Modify: `frontend/src/api/workforce.ts`、`frontend/src/api/workforce.test.ts`、`frontend/src/views/EmployeePortalPage.vue`、`frontend/src/views/workforce/EmployeesPanel.vue`
- Test: `workforce/tests/test_calendar_api.py`、`workforce/tests/test_ics.py`

**Interfaces:**
- Consumes: Task 5 的 `CalendarToken`、`_url`。
- Produces: `GET /workforce/api/calendar/{token}.ics`；`myCalendarUrl()`、`resetCalendarToken(employeeId)`。

- [ ] **Step 1: 写 ICS 纯函数失败测试**

```python
# workforce/tests/test_ics.py
from datetime import date

import pytest
from zoneinfo import ZoneInfoNotFoundError

from workforce.ics import build_calendar, escape_ics, fold_line


def test_escape_ics_special_characters():
    assert escape_ics("a,b;c\\d\ne") == "a\\,b\\;c\\\\d\\ne"


def test_fold_line_respects_75_bytes():
    line = "DESCRIPTION:" + "班次说明" * 30
    folded = fold_line(line)
    physical = folded.split("\r\n")
    assert all(len(part.encode("utf-8")) <= 75 for part in physical)
    assert physical[0].startswith("DESCRIPTION:")
    assert all(part.startswith(" ") for part in physical[1:])


def test_calendar_uses_utc_and_handles_night_shift():
    body = build_calendar(
        team_name="A店",
        timezone="Asia/Shanghai",
        events=[
            {
                "employee_id": "e1",
                "date": date(2026, 12, 7),
                "shift_id": "morning",
                "start_time": "08:00",
                "end_time": "16:00",
            },
            {
                "employee_id": "e1",
                "date": date(2026, 12, 8),
                "shift_id": "night",
                "start_time": "22:00",
                "end_time": "06:00",
            },
        ],
    )
    assert "DTSTART:20261207T000000Z" in body
    assert "DTEND:20261207T080000Z" in body
    assert "DTEND:20261208T220000Z" in body
    assert "SUMMARY:班次 night" in body
    assert body.endswith("END:VCALENDAR\r\n")


def test_calendar_invalid_timezone_raises():
    with pytest.raises(ZoneInfoNotFoundError):
        build_calendar(team_name="A店", timezone="Bad/Zone", events=[])
```

Run: `python -m pytest workforce/tests/test_ics.py -q`

Expected: FAIL（模块不存在）。

- [ ] **Step 2: 实现 ICS 纯函数**

```python
# workforce/ics.py
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo


def escape_ics(value: str) -> str:
    text = value.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
    return text.replace("\r\n", "\\n").replace("\n", "\\n").replace("\r", "\\n")


def fold_line(line: str) -> str:
    if len(line.encode("utf-8")) <= 75:
        return line
    parts: list[str] = []
    current = ""
    limit = 75
    for char in line:
        if len(current.encode("utf-8")) + len(char.encode("utf-8")) > limit:
            parts.append(current)
            current = char
            limit = 74  # continuation lines start with a space
        else:
            current += char
    parts.append(current)
    return "\r\n ".join(parts)


def _stamp(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def _local(day: date, hhmm: str, tz: ZoneInfo) -> datetime:
    hour, minute = (int(part) for part in hhmm.split(":"))
    return datetime.combine(day, time(hour, minute), tzinfo=tz)


def build_calendar(*, team_name: str, timezone: str, events: list[dict]) -> str:
    tz = ZoneInfo(timezone)
    now = datetime.now(UTC)
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//SSA//Workforce//CN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{escape_ics(team_name)} 班表",
    ]
    for event in events:
        start = _local(event["date"], event["start_time"], tz)
        end = _local(event["date"], event["end_time"], tz)
        if end <= start:
            end += timedelta(days=1)
        lines.extend(
            [
                "BEGIN:VEVENT",
                f"UID:{event['employee_id']}-{event['date'].isoformat()}@ssa-workforce",
                f"DTSTAMP:{_stamp(now)}",
                f"DTSTART:{_stamp(start)}",
                f"DTEND:{_stamp(end)}",
                f"SUMMARY:班次 {escape_ics(event['shift_id'])}",
                f"DESCRIPTION:{escape_ics(team_name)} {event['start_time']}-{event['end_time']}",
                "END:VEVENT",
            ]
        )
    lines.append("END:VCALENDAR")
    return "\r\n".join(fold_line(line) for line in lines) + "\r\n"
```

Run: `python -m pytest workforce/tests/test_ics.py -q -W error`

Expected: 4 passed。

- [ ] **Step 3: 写 feed 失败测试**

在 `workforce/tests/test_calendar_api.py` 补 import：

```python
from workforce.models import Assignment, Publication
```

追加：

```python
async def _seed_schedule(session):
    session.add(Publication(id="pub_v1", team_id="t1", session_id="s1", version=1,
                            period_start=date(2026, 12, 7), days=3, status="superseded",
                            result_hash="h1"))
    session.add(Publication(id="pub_v2", team_id="t1", session_id="s2", version=2,
                            period_start=date(2026, 12, 7), days=3, status="published",
                            result_hash="h2"))
    session.add(Employee(id="e2", team_id="t1", employee_no="E2", display_name="李四"))
    session.add(Assignment(id="a1", publication_id="pub_v1", employee_id="e1",
                           date=date(2026, 12, 7), shift_id="old", start_time="08:00", end_time="16:00"))
    session.add(Assignment(id="a2", publication_id="pub_v2", employee_id="e1",
                           date=date(2026, 12, 7), shift_id="morning", start_time="08:00", end_time="16:00"))
    session.add(Assignment(id="a3", publication_id="pub_v2", employee_id="e2",
                           date=date(2026, 12, 7), shift_id="morning", start_time="08:00", end_time="16:00"))
    await session.commit()


async def test_feed_returns_only_own_latest_published(client, session, as_identity):
    await _seed(session)
    await _seed_schedule(session)
    as_identity(Identity("u1", "E1", False))
    url = (await client.get("/workforce/api/me/calendar")).json()["url"]
    resp = await client.get(url)
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/calendar")
    assert "SUMMARY:班次 morning" in resp.text
    assert "SUMMARY:班次 old" not in resp.text
    assert "李四" not in resp.text


async def test_feed_invalid_token_is_404(client):
    assert (await client.get("/workforce/api/calendar/not-a-real-token.ics")).status_code == 404


async def test_feed_old_token_after_reset_is_404(client, session, as_identity):
    await _seed(session)
    await _seed_schedule(session)
    as_identity(Identity("u1", "E1", False))
    old_url = (await client.get("/workforce/api/me/calendar")).json()["url"]
    as_identity(Identity("u_mgr", "mgr", False))
    new_url = (
        await client.post("/workforce/api/employees/e1/calendar-token/reset")
    ).json()["url"]
    assert (await client.get(old_url)).status_code == 404
    assert (await client.get(new_url)).status_code == 200


async def test_feed_without_publication_is_empty_calendar(client, session, as_identity):
    await _seed(session)
    as_identity(Identity("u1", "E1", False))
    url = (await client.get("/workforce/api/me/calendar")).json()["url"]
    resp = await client.get(url)
    assert resp.status_code == 200
    assert "BEGIN:VCALENDAR" in resp.text
    assert "BEGIN:VEVENT" not in resp.text


async def test_feed_invalid_timezone_is_500(client, session, as_identity):
    await _seed(session)
    await _seed_schedule(session)
    team = await session.get(Team, "t1")
    team.timezone = "Bad/Zone"
    await session.commit()
    as_identity(Identity("u1", "E1", False))
    url = (await client.get("/workforce/api/me/calendar")).json()["url"]
    assert (await client.get(url)).status_code == 500
```

- [ ] **Step 4: 实现公开 feed**

在 `workforce/calendar_api.py` 补 import：

```python
import logging
from zoneinfo import ZoneInfoNotFoundError

from fastapi import Response
from sqlalchemy import select

from workforce.ics import build_calendar
from workforce.models import Assignment, Publication, Team

logger = logging.getLogger(__name__)
```

追加：

```python
@router.get("/calendar/{token}.ics")
async def calendar_feed(token: str, session: SessionDep) -> Response:
    row = await session.scalar(
        select(CalendarToken).where(CalendarToken.token == token)
    )
    if row is None:
        raise HTTPException(status_code=404, detail="not_found")
    employee = await session.get(Employee, row.employee_id)
    if employee is None:
        raise HTTPException(status_code=404, detail="not_found")
    team = await session.get(Team, employee.team_id)
    if team is None:
        raise HTTPException(status_code=404, detail="not_found")
    publication = await session.scalar(
        select(Publication)
        .where(
            Publication.team_id == team.id,
            Publication.status == "published",
        )
        .order_by(Publication.published_at.desc(), Publication.version.desc())
        .limit(1)
    )
    assignments = (
        []
        if publication is None
        else (
            await session.scalars(
                select(Assignment)
                .where(
                    Assignment.publication_id == publication.id,
                    Assignment.employee_id == employee.id,
                )
                .order_by(Assignment.date, Assignment.start_time)
            )
        ).all()
    )
    try:
        body = build_calendar(
            team_name=team.name,
            timezone=team.timezone,
            events=[
                {
                    "employee_id": item.employee_id,
                    "date": item.date,
                    "shift_id": item.shift_id,
                    "start_time": item.start_time,
                    "end_time": item.end_time,
                }
                for item in assignments
            ],
        )
    except ZoneInfoNotFoundError:
        logger.error("invalid team timezone team_id=%s timezone=%s", team.id, team.timezone)
        raise HTTPException(status_code=500, detail="invalid_timezone") from None
    return Response(
        content=body,
        media_type="text/calendar; charset=utf-8",
        headers={"Cache-Control": "no-cache"},
    )
```

- [ ] **Step 5: 运行后端测试**

Run: `python -m pytest workforce/tests/test_ics.py workforce/tests/test_calendar_api.py -q -W error`

Expected: 13 passed。

- [ ] **Step 6: 写前端失败测试并实现 API**

在 `frontend/src/api/workforce.test.ts` 追加：

```ts
import { myCalendarUrl, resetCalendarToken } from "./workforce";

it("loads and resets the calendar URL", async () => {
  const fetchMock = vi.fn(
    async (_url: RequestInfo | URL, _init?: RequestInit) =>
      new Response(JSON.stringify({ url: "/workforce-api/calendar/t.ics" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
  );
  vi.stubGlobal("fetch", fetchMock);
  await myCalendarUrl();
  await resetCalendarToken("emp_1");
  expect(fetchMock.mock.calls[0][0]).toBe("/workforce-api/me/calendar");
  expect(fetchMock.mock.calls[1][0]).toBe("/workforce-api/employees/emp_1/calendar-token/reset");
  expect(fetchMock.mock.calls[1][1]?.method).toBe("POST");
  vi.unstubAllGlobals();
});
```

`frontend/src/api/workforce.ts` 追加：

```ts
export function myCalendarUrl() {
  return request<{ url: string }>("/me/calendar");
}

export function resetCalendarToken(employeeId: string) {
  return request<{ url: string }>(
    `/employees/${encodeURIComponent(employeeId)}/calendar-token/reset`,
    { method: "POST" },
  );
}
```

- [ ] **Step 7: 员工端日历区块**

`EmployeePortalPage.vue` script 补：

```ts
const calendarUrl = ref("");
const calendarError = ref("");

async function loadCalendar(): Promise<void> {
  calendarError.value = "";
  try {
    const data = await api.myCalendarUrl();
    calendarUrl.value = `${window.location.origin}${data.url}`;
  } catch (e) {
    calendarError.value = e instanceof Error ? e.message : "日历订阅不可用";
  }
}

async function copyCalendar(): Promise<void> {
  await navigator.clipboard.writeText(calendarUrl.value);
}

onMounted(() => {
  void load();
  void loadCalendar();
});
```

删除原来的 `onMounted(load);`。模板在确认状态后加：

```vue
<div class="calendar card">
  <h3>订阅日历</h3>
  <p v-if="calendarError" class="form-error">{{ calendarError }}</p>
  <template v-else-if="calendarUrl">
    <input class="input" :value="calendarUrl" readonly />
    <div class="actions">
      <button type="button" class="btn" @click="copyCalendar">复制订阅链接</button>
    </div>
    <p class="hint">链接等同密码，只包含你的班次；泄露后请联系主管重置。</p>
  </template>
</div>
```

- [ ] **Step 8: 员工目录重置入口**

`EmployeesPanel.vue` script 补：

```ts
const resettingId = ref("");

async function resetCalendar(id: string): Promise<void> {
  if (!window.confirm("重置后旧日历链接立即失效，确认重置？")) return;
  error.value = "";
  inviteResult.value = "";
  resettingId.value = id;
  try {
    const data = await api.resetCalendarToken(id);
    inviteResult.value = `新日历链接：${window.location.origin}${data.url}`;
  } catch (e) {
    error.value = message(e);
  } finally {
    resettingId.value = "";
  }
}
```

表格操作列在「开通账号」按钮后加：

```vue
<button
  v-if="row.user_id"
  type="button"
  class="btn btn-sm"
  :disabled="Boolean(resettingId)"
  @click="resetCalendar(row.id)"
>
  {{ resettingId === row.id ? "重置中…" : "重置日历" }}
</button>
```

- [ ] **Step 9: 前端测试与构建**

Run: `cd frontend; npm run test:unit; npm run build`

Expected: 全部通过。

- [ ] **Step 10: 提交**

```bash
git add workforce/ics.py workforce/tests/test_ics.py workforce/calendar_api.py workforce/tests/test_calendar_api.py frontend/src/api/workforce.ts frontend/src/api/workforce.test.ts frontend/src/views/EmployeePortalPage.vue frontend/src/views/workforce/EmployeesPanel.vue
git commit -m "feat: serve employee calendar feeds and subscription UI"
```

---

### Task 7: README 与全量验证

**Files:**
- Modify: `README.md`

- [ ] **Step 1: 更新 README**

在 workforce 使用流程后补一节：

```markdown
### 排班待办、导出与日历订阅

- **排班待办**：管理员/主管登录后进入「排班待办」，按团队查看最新一期班表的待确认/已拒绝数量，点击进入发布详情。
- **批量提醒**：发布详情点「提醒未确认」，会给未确认且有账号的员工写站内通知，并生成可复制到群里的提醒文案；不会提醒已确认/已拒绝/无账号员工。
- **导出**：支持「导出 CSV」（UTF-8 BOM，Excel 可直接打开）与「打印」员工×日期网格（A4 横向）。
- **日历订阅**：员工在「我的班表」复制个人订阅 URL，可添加到系统日历；新版本发布后自动更新。链接只包含本人班次，泄露后由主管在「员工」页「重置日历」。
- **审计**：批量提醒与日历链接重置写入 `audit_log`（`publication.remind`、`employee.calendar_reset`）。
```

- [ ] **Step 2: 后端全量**

Run: `python -m pytest -q -W error`

Expected: 全部 passed，`llm` 用例默认 deselected。

Run: `python -m ruff check .`

Expected: 无输出。

- [ ] **Step 3: 前端全量**

Run: `cd frontend; npm run test:unit; npm run build`

Expected: 全部通过。

- [ ] **Step 4: Docker 与端到端**

Run: `docker compose up -d --build`

Expected: 9 容器 healthy。

按顺序验证：

1. admin 登录 → 「排班待办」显示 A店 待确认/已拒绝数量；
2. 进入发布详情 → 「提醒未确认」→ 员工通知未读 +1；
3. 「导出 CSV」→ 中文表头与确认状态正确；
4. 「打印」→ 员工×日期网格，导航/按钮不出现；
5. 员工端复制日历 URL → `curl <url>` 返回 `BEGIN:VCALENDAR` 且只含本人班次；
6. 主管「重置日历」→ 旧 URL 404，新 URL 200。

- [ ] **Step 5: 提交**

```bash
git add README.md
git commit -m "docs: document workforce operations workflow"
```

---

## 计划自审

- **Spec 覆盖**：§5.1→Task 1；§5.2→Task 2/3；§5.3→Task 4；§5.4→Task 5/6；§6→Task 3/4/6；§7→Task 2/5；§8→各任务错误分支；§9→各任务测试与 Task 7。
- **占位符扫描**：无 TBD/TODO；所有代码步骤含可执行片段。
- **类型一致性**：`OperationsSummaryItem`、`PublicationDetail`、`CalendarToken`、`buildPrintGrid` 在前后任务中命名一致。
- **Review Focus 对应测试**：团队隔离（Task 1）、提醒对象（Task 2）、日历不泄露（Task 6）、时间正确（Task 6）、Excel 可读（Task 4）均有测试。

