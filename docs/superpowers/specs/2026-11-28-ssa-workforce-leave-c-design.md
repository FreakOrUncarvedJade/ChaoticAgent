# SSA Workforce C 组设计（请假闭环 MVP）

- 日期：2026-11-28
- 状态：待确认
- 依赖：A 组（待办 / 催确认 / 导出 / 日历订阅）、B 组（成本与覆盖）已交付
- 依据：`2026-11-27-ssa-workforce-platform-design.md` §7.3 请假流程，本设计是其可交付的最小子集
- 不在本设计内：换班 / 代班（§7.4）、缺口候选与补位（§7.5）、LLM 解析与文案、主管代录、员工撤回申请、通知期校验、假期余额

## 1. 背景与目标

排班发出后，员工仍需请假，主管目前只能线下沟通，班表与「已批准请假」两套事实并存。本设计打通一条闭环：

1. 员工在「我的班表」提交请假日期与原因；
2. 主管在「团队排班 → 请假」看到申请与影响（哪一期、哪些班次），批准或拒绝；
3. 批准后：写入不可用日期（后续排班自动避开）；若影响**已发布**班表，生成新版本并重置受影响确认、发通知；
4. 全程审计留痕。

## 2. 范围

- 新表 `leave_requests`；
- 员工端提交、查看本人申请；
- 主管端团队申请列表与审批；
- 审批生效：`availability(unavailable)` 写入、按需派生新版本、确认与通知、审计；
- 待办汇总增加「待审批请假」计数与入口；
- README 与员工端文案。

不新增运行时依赖、不调用 orchestrator、不自动补位。

## 3. 数据模型

只新增一张表（workforce 库只有 `create_all`）：

```python
class LeaveRequest(Base):
    __tablename__ = "leave_requests"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    employee_id: Mapped[str] = mapped_column(String(40), index=True)
    team_id: Mapped[str] = mapped_column(String(40), index=True)
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date] = mapped_column(Date)
    reason: Mapped[str] = mapped_column(String(300))
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending/approved/rejected
    decision_note: Mapped[str] = mapped_column(String(300), default="")
    decided_by: Mapped[str] = mapped_column(String(40), default="")
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
```

- 批准后写 `Availability(kind="unavailable", status="active", start_date, end_date, created_by=审批人, note=请假原因)`，与现有「不可用」同源，`/internal/snapshot` 自动生效。
- 不为请假单独建「不可用」表，避免第二套事实。

## 4. 状态机与校验

```
pending ──approve──> approved
pending ──reject───> rejected
```

提交校验（全部 fail-loud）：

| 条件 | 结果 |
|---|---|
| 当前用户没有 employee 记录 | 404 `not_found` |
| `reason.strip()` < 2 字 | 422 `leave_reason_required` |
| `start_date > end_date` | 422 `invalid_date_range` |
| `start_date` 早于团队时区今天 | 422 `leave_in_past` |
| 与本人 `pending` 或 `approved` 申请日期重叠 | 409 `leave_overlap` |

审批校验：

| 条件 | 结果 |
|---|---|
| 申请不存在 / 跨团队 | 404 `not_found` |
| 状态不是 `pending` | 409 `leave_already_decided` |
| `end_date` 早于团队时区今天 | 409 `leave_expired` |
| 拒绝但备注 < 2 字 | 422 `decision_note_required` |

「今天」一律按团队 `timezone` 计算（与日历订阅同一口径），不做 UTC 猜测。

## 5. 接口

### 5.1 员工提交

`POST /workforce/api/me/leave-requests`

```json
{ "start_date": "2026-12-10", "end_date": "2026-12-11", "reason": "家中有事" }
```

201 响应（含影响预览，便于前端提前告知）：

```json
{
  "id": "lv__...",
  "employee_id": "emp__...",
  "start_date": "2026-12-10",
  "end_date": "2026-12-11",
  "reason": "家中有事",
  "status": "pending",
  "decision_note": "",
  "created_at": "2026-11-28T05:00:00Z",
  "impact": {
    "publications": [
      {
        "publication_id": "pub__...",
        "version": 2,
        "assignments": [
          { "date": "2026-12-10", "shift_id": "morning", "start_time": "09:00", "end_time": "17:00" }
        ]
      }
    ],
    "assignment_count": 1
  }
}
```

- 影响只统计**当前 `published`** 版本中属于本人的 assignment；无影响时 `publications=[]`、`assignment_count=0`。
- 提交同时给该团队全部主管写站内通知（`type="leave"`，title=`新的请假申请`，link=`/workforce?tab=leaves`），并写审计 `leave.submit`。

### 5.2 员工查看本人申请

`GET /workforce/api/me/leave-requests` → `{ "items": [...] }`，按 `created_at` 倒序，不含 impact。

### 5.3 主管查看团队申请

`GET /workforce/api/leave-requests?team_id=&status=`（`status` 可选，缺省全部）

- 权限：admin 全部团队；manager 仅被授权团队；其余 404。
- 每项带 `employee_no`、`employee_name`、`impact`（计算方式同 5.1），按 `status=pending` 优先、`created_at` 升序。
- 查询预算：团队内固定 4 条查询（申请、员工、当前 published 版本、相关 assignment），不随申请数增长。

### 5.4 审批

`POST /workforce/api/leave-requests/{request_id}/decision`

```json
{ "action": "approve", "note": "" }
```

批准响应：

```json
{
  "id": "lv__...",
  "status": "approved",
  "availability_id": "av__...",
  "revisions": [
    { "publication_id": "pub_new", "version": 3, "removed_assignments": 1 }
  ]
}
```

拒绝响应：`{"id": "...", "status": "rejected", "decision_note": "..."}`，`revisions=[]`。

## 6. 审批生效（核心）

批准时按顺序执行，单事务提交：

1. 校验状态与时效（见 §4）。
2. 写 `Availability`（`unavailable`，覆盖整个请假区间）。
3. **派生新版本**：对每个「当前 `published` 且周期与请假区间相交」的发布，若本人在该区间内有 assignment，则：
   - `version = max(version) + 1`（同团队同 `period_start`），旧版本置 `superseded`；
   - 复制原 assignment 行，剔除「本人 + 请假区间内」的行，其余原样保留（重新生成 id）；
   - `payload.solution.assignments` 同步剔除，保证 `payload` 与行数据一致；
   - `result_hash = sha256(team_id|period_start|version|排序后的 assignment 键)`，与 orchestrator 发布共用唯一约束但不冲突；
   - `session_id`、`period_start`、`days`、`published_by`（写审批人）沿用；
   - 确认处理：
     - 新版本中仍有班次的员工：班次集合未变且上一版 `confirmed` → 继承 `confirmed`；否则 `pending` 并写 `plan updated` 通知；
     - 新版本中已无班次的员工（即请假本人）**不写** `Confirmation` 行：避免给「本周期无班次」的人制造无法处理的待确认项，也不污染待办计数（与发布流程的差异在此显式说明）；
   - 审计 `publication.leave_revision`，detail 含 `leave_request_id`、`publication_id`、`version`、`removed_assignments`。
4. 通知员工：`请假已批准`，正文含日期区间与（如有）新版本号。
5. 写审计 `leave.approve`（`leave.reject` 同理），detail 含申请 id、员工、日期、生成的新版本列表。
6. 不自动补位、不改班次需求：缺口由 B 组覆盖看板与后续 Phase 3 处理。

**多期情况**：请假区间跨多个已发布周期时逐个周期派生新版本，每个周期一次，互不影响。

**空版本**：若被移除者是该期唯一排班员工，派生出的新版本允许没有任何 assignment（与发布接口的 `empty_schedule` 不同：请假是减法，空班表是合法结果），不写任何确认行。

**并发与一致性**：审批用条件更新（`WHERE status='pending'`）抢占，重复审批返回 409；版本/哈希冲突映射为 409 `leave_decision_conflict`；`payload.solution.assignments` 结构异常时整体回滚并返回 500 `invalid_publication_payload`，绝不写入与行数据不一致的版本。批准时还会复查是否与本人其它已批准请假重叠（409 `leave_overlap`）。

**确认继承复用**：把 `publications_api.py` 内联的继承判定抽成纯函数 `inherits_confirmation(previous_status, previous_assignments, new_assignments)`，发布与请假派生共用（单一事实源），行为不变，由现有发布测试守护。

## 7. 前端

### 7.1 员工端（`/me`）

- 新增「请假」卡片：起止日期（`input type=date`）、原因、提交按钮。
- 提交成功后展示影响：`影响 2 个班次（第 2 版）` 或 `不影响已发布班表`。
- 下方「我的申请」列表：状态（待审批 / 已批准 / 未通过）、日期、原因、审批备注。
- 校验失败逐条显示中文（日期区间、过去日期、重叠、原因太短）。

### 7.2 主管端（`/workforce` 新增「请假」标签）

- `Tab` 联合类型增加 `leaves`，标签按钮与面板 `LeaveRequestsPanel.vue`（props `teamId`）。
- 列表列：员工、日期、原因、影响（`v2 · 1 个班次` 或 `不影响`）、状态、操作。
- 待审批行提供「批准」「拒绝」；拒绝弹窗要求填写备注（≥2 字）；操作成功后刷新列表并提示（批准需展示生成的新版本号）。
- 已处理行只读展示审批人与备注。

### 7.3 待办页

- `operations/summary` 每项新增 `pending_leaves`（该团队 `pending` 申请数，一次分组计数查询）。
- 卡片在有值时显示 `待审批请假 N`，点击跳转 `/workforce?team=<id>&tab=leaves`。

### 7.4 纯函数

`frontend/src/views/workforce/leaveLogic.ts`：

- `leaveStatusText(status)` → 待审批 / 已批准 / 未通过；
- `leaveImpactText(impact)` → `不影响已发布班表` / `影响 N 个班次（vN）`；
- `validateLeaveForm({start,end,reason}, today)` → `string[]`（空数组表示可提交）；
- `canDecide(status)` → `status === "pending"`。

## 8. 审计

| action | 触发 | detail |
|---|---|---|
| `leave.submit` | 员工提交 | request_id、employee_id、team_id、start、end |
| `leave.approve` / `leave.reject` | 主管审批 | request_id、employee_id、dates、revisions、note |
| `publication.leave_revision` | 派生新版本 | leave_request_id、publication_id、version、removed_assignments |

## 9. 测试

后端 `workforce/tests/test_leave_api.py`：

1. 提交：201、状态 pending、主管收到通知、审计 `leave.submit`、impact 正确。
2. 校验：无 employee 记录 404；原因过短 422；起止倒置 422；开始日期在过去 422（按团队时区）；重叠 pending 409；重叠 approved 409。
3. 员工列表：只含本人，倒序。
4. 主管列表：仅本团队；他队 404；员工 404；pending 优先排序；impact 与提交时一致。
5. 批准无影响：写 availability、无新版本、通知员工、审计、`revision` 为空。
6. 批准有影响：旧版 `superseded`、新版 `published` 且版本号 +1；本人班次被删；他人班次保留且仍 `confirmed` 且无新通知；本人**没有**确认行；`me/schedule` 返回新版本。
7. 重复审批 409 `leave_already_decided`。
8. 过期申请批准 409 `leave_expired`。
9. 拒绝：需备注（422），无 availability、无新版本、通知员工、审计。
10. 跨团队审批 404。
11. availability 出现在 `/internal/snapshot` 的 `unavailable` 中（未来周期）。
12. 多期：请假区间跨两个已发布周期 → 两个新版本、两次审计。
13. `inherits_confirmation` 纯函数：班次未变 + 已确认 → True；班次改动 / 未确认 → False（发布流程回归由既有用例守护）。
14. 审批并发冲突（同一请求被重复处理导致 `IntegrityError`）→ 409 `leave_decision_conflict`。
15. 请假人是该期唯一排班员工：新版本无 assignment、无确认行且状态为 `published`。
16. 审批时与本人已批准请假重叠 → 409 `leave_overlap`，申请保持 `pending`。
17. `payload.solution.assignments` 结构异常 → 500 `invalid_publication_payload`，整体回滚（申请仍 `pending`、无 availability）。

前端：

- `leaveLogic.test.ts` 覆盖四个纯函数（含跨日期区间、过去日期、原因长度）；
- API 函数测试（提交、列表、审批、错误映射）；
- `npm run test:unit`、`npx vue-tsc --noEmit`、`npm run build` 通过。

## 10. 实施顺序

1. **commit 1**：`LeaveRequest` 表、提交/我的列表/团队列表接口、影响预览、通知与审计、`pending_leaves` 汇总字段、后端测试。
2. **commit 2**：审批接口、availability 写入、新版本派生、`inherits_confirmation` 抽取、通知与审计、后端测试。
3. **commit 3**：员工端请假卡片、主管「请假」标签页、待办卡片入口、纯函数与测试、README。

每步先写失败测试；不新增依赖；不改既有接口语义（汇总只加字段）。