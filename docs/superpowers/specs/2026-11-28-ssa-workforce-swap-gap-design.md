# SSA Workforce D/E 组设计（换班代班 + 缺口补位）

- 日期：2026-11-28
- 状态：待确认
- 依赖：A 组（待办/导出/日历）、B 组（成本与覆盖）、C 组（请假闭环，含 `revisions` 派生版本）
- 依据：`2026-11-27-ssa-workforce-platform-design.md` §7.4、§7.5
- 不在本设计内：LLM 解析/问答/候选排序/文案生成（Phase 3 的 LLM 部分）、缺勤打卡、跨团队换班、通知渠道扩展

## 1. 背景与目标

请假闭环解决了「员工不上班」，但主管仍要处理两类高频问题：

1. 员工之间想互换或转让班次，目前只能线下沟通再手工改表；
2. 班表出现缺口（请假删除、员工拒绝确认）后，主管不知道谁能顶、顶了是否超时。

本设计把这两件事做成完整闭环，且复用 C 组已有的「派生新版本 + 确认继承」机制：

- 员工发起换班/转让 → 对方接受 → 主管批准 → 原子生成新版本；
- 主管在发布详情看到缺口，查看合格候选人（含不合规原因），点选补位 → 生成新版本。

## 2. 范围

- 新表 `swap_requests`（换班/转让申请，含对方确认）；
- 缺口**不落库**：按当前 `published` 版本与需求实时计算；
- 规则校验模块（技能、周工时、可用性、同日冲突、锁定班次）供提交/审批/补位共用；
- `revisions` 泛化为通用「增删班次」派生，请假与换班/补位共用；
- 员工端换班入口、主管端换班审批标签、发布详情缺口与补位区块；
- README 与文案。

## 3. 数据模型

只新增一张表：

```python
class SwapRequest(Base):
    __tablename__ = "swap_requests"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    team_id: Mapped[str] = mapped_column(String(40), index=True)
    publication_id: Mapped[str] = mapped_column(String(40), index=True)
    kind: Mapped[str] = mapped_column(String(16))                 # swap | giveaway
    requester_id: Mapped[str] = mapped_column(String(40), index=True)
    target_employee_id: Mapped[str] = mapped_column(String(40), index=True)
    date: Mapped[date] = mapped_column(Date)
    shift_id: Mapped[str] = mapped_column(String(40))
    target_date: Mapped[date | None] = mapped_column(Date, nullable=True)   # swap 必填
    target_shift_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    reason: Mapped[str] = mapped_column(String(300), default="")
    status: Mapped[str] = mapped_column(String(24), default="pending_target")
    target_note: Mapped[str] = mapped_column(String(300), default="")
    target_decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    approver_id: Mapped[str] = mapped_column(String(40), default="")
    approver_note: Mapped[str] = mapped_column(String(300), default="")
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
```

状态机：

```
pending_target ──对方接受──> pending_manager ──主管批准──> approved
      │                          │
      ├──对方拒绝──> rejected     ├──主管拒绝──> rejected
      └──本人撤回──> cancelled     └──版本已变──> 保持 pending_manager（409 swap_stale）
```

**缺口不建表**的理由：缺口 = 需求 − 已排，B 组已把这套口径收敛在 `analytics.coverage_summary`；再落一张 `gaps` 表就会出现第二套事实，且任何版本变化都要同步。补位成功后版本变了，缺口自然重算为 0。

## 4. 规则校验（单一实现）

新模块 `workforce/shift_rules.py`，纯函数 + 一个便捷入口 `validate_change(...)`，供换班提交、换班审批、补位三处调用，输出 `violations: list[{"code", "message"}]`：

| code | 规则 |
|---|---|
| `shift_not_found` | 班次不在该发布版本的 `problem.shifts` 中 |
| `assignment_missing` | 该员工在该版本没有这个班次（或已被删除） |
| `assignment_locked` | `assignment.locked = true` |
| `same_day_conflict` | 目标员工当天已有其它班次（本设计不允许同日多班） |
| `skill_mismatch` | 员工 `skills` 未覆盖班次 `required_skills` |
| `unavailable` | 当天命中已批准的 `availability(unavailable)` |
| `weekly_hours_exceeded` | 变更后该 ISO 周总工时 > `max_weekly_hours` |
| `inactive_employee` | 员工 `active = false` |

约定：

- 周工时按「同一发布版本内、同一 ISO 周」累加（与 B 组预警同一 `shift_hours` 口径），先减去换出班次再加换入班次；
- 可用性按日期区间匹配（`start_date <= date <= end_date`），与请假写入的数据同源；
- 技能取 `problem.shifts[].required_skills`，员工取 `employees.skills`，空需求视为无要求。

任何违规在提交时直接 422 `swap_rule_violation`（带 `violations`）；审批与补位时重新校验，失败返回 409/422 并附同样结构，**绝不静默放行**。

## 5. 换班 / 代班接口

### 5.1 员工查看同事

`GET /workforce/api/me/teammates` → `{items: [{employee_id, employee_no, display_name}]}`

- 仅本人团队、`active` 员工，不含自己；只返回这三个字段。

### 5.2 提交

`POST /workforce/api/me/swap-requests`

```json
{
  "publication_id": "pub__...",
  "kind": "swap",
  "target_employee_id": "emp__...",
  "date": "2026-12-10",
  "shift_id": "morning",
  "target_date": "2026-12-12",
  "target_shift_id": "evening",
  "reason": "那天有事"
}
```

- `kind = giveaway` 时不需要 `target_date` / `target_shift_id`（传了则 422 `invalid_swap_payload`）。
- `publication_id` 必须是本团队当前 `published` 版本；否则 404。
- 提交前跑 §4 校验；通过后状态 `pending_target`，通知目标员工（`type="swap"`，link `/me`），写审计 `swap.submit`。
- 返回申请详情 + `validation`（通过时的空数组或摘要，便于前端展示「双方工时变化」）。

### 5.3 本人申请与待我确认

`GET /workforce/api/me/swap-requests` → 我发起的 + 指向我的，按 `created_at` 倒序。

### 5.4 对方确认

`POST /workforce/api/swap-requests/{id}/target-decision` `{action: accept|reject, note?}`

- 仅目标员工本人；状态必须 `pending_target`，否则 409 `swap_already_decided`。
- 接受 → `pending_manager`，通知团队主管，审计 `swap.target_accept`。
- 拒绝 → `rejected`，通知发起人，审计 `swap.target_reject`。

### 5.5 本人撤回

`POST /workforce/api/me/swap-requests/{id}/cancel`

- 仅发起人、状态 `pending_target`；置 `cancelled`，通知目标员工，审计 `swap.cancel`。

### 5.6 主管列表与审批

`GET /workforce/api/swap-requests?team_id=&status=`

- admin 全部团队；manager 仅被授权团队；其余 404。
- 含双方姓名工号、班次摘要、`validation`（空数组表示当前仍合规）。

`POST /workforce/api/swap-requests/{id}/decision` `{action: approve|reject, note?}`

- 状态必须 `pending_manager`。
- 拒绝：需备注 ≥2 字（422 `decision_note_required`），通知双方，审计 `swap.reject`。
- 批准：
  1. 重新跑 §4 校验（版本可能已变）；违规 → 409 `swap_stale` + `violations`，申请保持 `pending_manager`；
  2. 派生新版本：移除双方原班次、写入换入班次（`swap` 两条互换，`giveaway` 一条转移）；
  3. 确认按 `inherits_confirmation` 处理：受影响员工重置 `pending` 并收到 `班表已更新` 通知，其余保持；
  4. 通知双方结果、写审计 `swap.approve` 与 `publication.swap_revision`；
  5. 全程一个事务，冲突（同版本并发）→ 409 `swap_conflict`。

## 6. 缺口与补位接口

### 6.1 查缺口

`GET /workforce/api/publications/{publication_id}/gaps`

- 权限同发布详情（admin / 本团队 manager，其余 404）。
- 直接复用 `analytics.coverage_summary`：`gap > 0` 的条目，附带班次时间与 `required_skills`：

```json
{
  "publication": {"id": "pub__...", "version": 3},
  "basis": "shift_demand",
  "items": [
    {"date": "2026-12-10", "shift_id": "morning", "demand": 3, "assigned": 2, "gap": 1,
     "start_time": "09:00", "end_time": "17:00", "required_skills": ["收银"]}
  ]
}
```

- `basis = "interval_demand"` 时 `items = []`（与 B 组同口径：时间片需求无法给班次级缺口）。

### 6.2 候选人

`GET /workforce/api/publications/{publication_id}/gaps/candidates?date=&shift_id=`

```json
{
  "items": [
    {"employee_id": "emp__...", "employee_no": "A003", "employee_name": "王五",
     "weekly_hours": 32.0, "hours_after": 40.0, "cost_delta": 160.0}
  ],
  "excluded": [
    {"employee_id": "emp__...", "employee_no": "A004", "employee_name": "赵六", "reason": "当天已排班"}
  ]
}
```

- 候选：本团队、`active`、通过 §4 全部规则；
- 排序：`cost_delta` 升序 → `hours_after` 升序 → 工号升序（代码排序，无 LLM）；
- 被排除者给出首条中文原因，便于主管判断「为什么没人」。

### 6.3 补位

`POST /workforce/api/publications/{publication_id}/gaps/fill`

```json
{ "date": "2026-12-10", "shift_id": "morning", "employee_id": "emp__..." }
```

- 重新校验（缺口是否仍存在 → 409 `gap_filled`；资格 → 422 `not_eligible` + `violations`）；
- 派生新版本：新增一条 assignment 并把该员工加入确认重置；写审计 `publication.gap_fill`；通知该员工。
- 返回 `{publication_id, version, date, shift_id, employee_id}`。

## 7. 派生版本复用

把 C 组的 `revisions.derive_publication_without_leave` 泛化为：

```python
@dataclass(frozen=True)
class RevisionChange:
    remove: list[tuple[str, date, str]]   # (employee_id, date, shift_id)
    add: list[dict]                       # employee_id/date/shift_id/start_time/end_time

async def derive_publication(session, publication, change, published_by) -> tuple[Publication, int] | None
```

- 无实际变化（remove 全不存在且 add 全已存在）→ 返回 `None`，不产生空版本；
- `payload.solution.assignments` 同步增删（结构异常 → `InvalidPublicationPayload`，整体回滚）；
- 请假、换班、补位都走这一个函数；`derive_publication_without_leave` 保留为薄封装，行为不变，由 C 组测试守护。

## 8. 前端

### 8.1 员工端（`/me`）

- 「我的班表」每个班次行增加「换班 / 转让」入口，弹出表单：
  - 类型：换班 / 转让；
  - 同事下拉（`/me/teammates`）；
  - 转让：确认自己的班次；换班：再选对方的一个班次；
  - 原因；
  - 提交后展示状态与对方是否接受。
- 新增「我的换班」列表：我发起的与待我确认的，待确认时提供「接受 / 拒绝」，`pending_target` 的本人申请可「撤回」。
- 规则违规按 `violations[].message` 逐条展示。

### 8.2 主管端（`/workforce`）

- 新增「换班」标签 `SwapRequestsPanel.vue`：列表含双方、班次、状态、当前校验结果；`pending_manager` 行提供批准/拒绝（弹窗填备注），批准后在提示中展示新版本号。
- 发布详情新增「缺口与补位」区块 `GapPanel.vue`：
  - 缺口表（日期/班次/需求/已排/缺口）；
  - 点「补位」→ 候选人抽屉：显示工时、补后工时、成本变化；不合规者折叠展示原因；
  - 选中确认 → 提示新版本号并刷新缺口与详情。
- 待办页：`pending_leaves` 之外新增 `pending_swaps`（本团队待处理：`pending_target` 不计入主管待办，只计 `pending_manager`），卡片显示「待审批换班 N」。

### 8.3 纯函数

- `swapLogic.ts`：`swapStatusText`、`swapKindText`、`canTargetDecide(request, myEmployeeId)`、`canCancel(request, myEmployeeId)`、`swapViolationText(violations)`；
- `gapLogic.ts`：`gapRows(coverage)`、`candidateLabel(candidate)`、`gapEmptyText(basis, items)`。

## 9. 权限与错误语义

- 404 `not_found`：跨团队、他人申请、非本团队发布、不存在的申请。
- 422：
  - `swap_rule_violation` / `not_eligible`：带 `violations`（code + 中文 message）；
  - `invalid_swap_payload`：`giveaway` 带了对方班次、缺 `target_date` 等；
  - `decision_note_required`：拒绝无备注。
- 409：`swap_already_decided`、`swap_stale`、`swap_conflict`、`gap_filled`。
- 500：`invalid_publication_payload`（沿用 C 组语义）。

## 10. 审计

| action | 触发 | detail |
|---|---|---|
| `swap.submit` | 员工提交 | request_id、kind、双方、日期班次 |
| `swap.target_accept` / `swap.target_reject` | 对方确认 | request_id、note |
| `swap.cancel` | 本人撤回 | request_id |
| `swap.approve` / `swap.reject` | 主管审批 | request_id、版本、note |
| `publication.swap_revision` | 换班派生版本 | request_id、publication_id、version |
| `publication.gap_fill` | 补位派生版本 | publication_id、version、date、shift_id、employee_id |

## 11. 测试

后端 `test_swap_api.py`：

1. 同事列表只含本团队在职员工且不含自己。
2. 提交换班：201、状态 `pending_target`、通知对方、审计。
3. 规则校验：技能不符、当天已有班、不可用、周工时超限、锁定班次、非当前发布版本 → 422 + 对应 code（逐条参数化）。
4. `giveaway` 传 `target_*` → 422；`swap` 缺 `target_shift_id` → 422。
5. 对方接受 → `pending_manager` + 通知主管；对方拒绝 → `rejected` + 通知发起人；非目标员工操作 → 404。
6. 撤回：仅本人且 `pending_target`；随后对方确认 → 409。
7. 主管批准：新版本 `published`、旧版 `superseded`、两条班次互换正确、双方确认重置为 `pending`、收到通知、审计含 `publication.swap_revision`。
8. 批准前版本已变化（他处请假派生新版本）→ 409 `swap_stale`，申请保持 `pending_manager`。
9. 主管拒绝无备注 → 422；跨团队审批 → 404。
10. 并发冲突：同一版本两个换班审批，第二个 409 `swap_conflict`（构造 IntegrityError）。

后端 `test_gaps_api.py`：

1. 缺口计算：请假删掉一人后该日该班出现 `gap = 1`；无缺口时 `items = []`。
2. 候选人：排除当天已排班、请假中、技能不符、超周工时者，并给出 `reason`；候选按成本升序。
3. 补位：新增 assignment、版本 +1、旧版 `superseded`、该员工确认 `pending` 并收到通知、审计。
4. 已补满后再补 → 409 `gap_filled`；不合格员工 → 422 `not_eligible`。
5. 权限：员工 404、他队 manager 404。
6. `interval_demand` 发布 → `items = []`。

`revisions` 回归：请假用例保持通过；新增 `derive_publication` 的 remove+add 混合用例（换班）与「无变化返回 None」。

前端：

- `swapLogic.test.ts` / `gapLogic.test.ts`；
- API 函数测试（提交、确认、审批、缺口、候选、补位、错误映射）；
- `npm run test:unit`、`npx vue-tsc --noEmit`、`npm run build` 通过。

## 12. 实施顺序

1. **commit 1**：`shift_rules.py` + `revisions` 泛化 + 换班表与提交/确认/撤回/列表/审批接口 + 后端测试。
2. **commit 2**：员工端换班入口与「我的换班」、主管「换班」标签、`swapLogic`、API 测试。
3. **commit 3**：缺口/候选人/补位接口 + 待办 `pending_swaps` + 后端测试。
4. **commit 4**：发布详情「缺口与补位」区块、`gapLogic`、待办入口、README。

每步先写失败测试；不新增依赖；既有接口只允许新增字段。
