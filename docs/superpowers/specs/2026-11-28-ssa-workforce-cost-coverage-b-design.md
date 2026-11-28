# SSA Workforce 运营闭环 B 组设计（人力成本与覆盖看板）

- 日期：2026-11-28
- 状态：待确认
- 依赖：A 组（待办 / 催确认 / CSV + 打印 / 日历订阅）已交付
- 不在本设计内：预算与实际工资（无数据源）、考勤工时、请假与换班（C 组）、跨团队成本汇总、历史多期趋势图

## 1. 背景与目标

A 组解决了「发出去、催确认、导出」。主管紧接着要回答两个问题：这一期要花多少钱、每天人手够不够。当前系统只能看到「谁上什么班」：`Employee.hourly_cost` 已存在但没被使用，`problem.shifts[].demand` 也随发布落库却无人读取。

目标：

- 在发布详情一屏看到本期人力成本，可按员工 / 日期 / 班次下钻；
- 看到「日期 × 班次」的已排人数与需求对比，直接标出缺口与超员；
- 看到与同一周期上一版本的成本、缺口差量；
- 数据缺失（时薪为 0、需求声明不可用）必须显式提示，禁止静默按 0 计算。

## 2. 范围

- 只读接口 `GET /workforce/api/publications/{publication_id}/analytics`；
- `GET /workforce/api/operations/summary` 逐团队新增成本摘要字段（附加字段，不改变既有语义）；
- 发布详情新增「成本与覆盖」区块；
- 待办页团队卡片显示本期成本与工时；
- 前端纯函数与测试；
- README 补充说明。

不新增数据库表、不新增运行时依赖、不改发布 / 确认语义。

## 3. 计算口径（单一事实源）

- **工时**：`Assignment.start_time` / `end_time`（`HH:MM`）。`end <= start` 视为跨天，分钟数 = `end + 24*60 - start`；小时数 = 分钟数 / 60，四舍五入 2 位。例：`22:00–06:00` = 8.00h。
- **成本**：`工时 × Employee.hourly_cost`，单条与合计四舍五入 2 位。金额单位沿用 `hourly_cost` 的录入单位，不做币种换算。
- **时薪未配置**：`hourly_cost == 0` 或员工记录已不存在时，该员工不计入成本合计，列入 `missing_hourly_cost`（姓名回退为 `employee_id`），前端提示「未配置时薪 N 人，未计入合计」。
- **需求**：来自 `Publication.payload["problem"]["shifts"]`。单日需求 = `demand_by_weekday[date.weekday()]`（存在时）否则 `demand`；再与 `coverage` 约束声明的 `min_by_shift` 取较大者，即 `max(模板需求, min_by_shift)`。这与求解器 `ScheduleProblem.effective_demand` 及 `solver/verify.py` 的校验口径一致，不另立规则。
- **覆盖基准**：若 `problem.demand_intervals` 非空，或 `problem.constraints` 中存在 `type == "coverage"` 且 `params.source == "interval_demand"`，说明该班表按时间片需求排班，班次级 `demand` 不代表真实需求；此时 `basis = "interval_demand"`，`items = []`，`total_gap = 0`，前端提示「该班表按时间片需求排班，不提供班次级缺口」。
- **覆盖条目**：按 `(date, shift_id)` 聚合 assignment 条数（唯一约束保证同日同班同员工不重复）。`gap = demand - assigned`，正数为缺口，负数为超员。
- **需求不可用**：`shifts` 非法、`demand` 非整数、`demand_by_weekday` 键值非法时，该班次 id 进入 `unconfigured_shifts`，不参与缺口计算，前端提示。
- **周工时预警**：按 ISO 周（周一为起点）聚合员工工时；仅当该周 7 天全部落在周期 `[period_start, period_start + days - 1]` 内才判定，避免周期截断误报；`hours > max_weekly_hours` 时列入 `overtime_warnings`。
- **版本对比**：同 `team_id` + 同 `period_start` 下 `version < 当前 version` 的最大版本（不论 `status`）；不存在则 `previous = null`。只给差量，不重复明细。
- **单一事实源**：工时解析、成本累加、时薪缺失判定收敛在新模块 `workforce/analytics.py`，由待办汇总与发布分析共用；两处不得各写一份。

## 4. 接口

### 4.1 待办汇总扩展

`GET /workforce/api/operations/summary` 的每个 item 新增 `cost` 字段（附加字段，既有字段与排序不变）：

```json
{
  "team_id": "team__...",
  "team_name": "A店",
  "publication": { "id": "pub__...", "version": 2, "period_start": "2026-12-07", "days": 7, "status": "published", "published_at": "2026-11-27T09:30:00Z" },
  "counts": { "pending": 3, "confirmed": 8, "declined": 1, "total": 12 },
  "cost": { "total": 1234.5, "hours": 56.0, "missing_hourly_cost_count": 1 }
}
```

- 该团队没有发布时 `cost` 为 `null`。
- 计算对象仅限该团队最新 `published` 版本，口径与 4.2 完全一致（复用 `workforce/analytics.py`）。
- 查询预算：在所有团队的最新发布确定后，固定新增 2 条查询（一次取全部 `assignment`、一次取涉及员工）；禁止按团队循环查询。
- 权限与 403 `forbidden` 语义不变。

### 4.2 发布分析

`GET /workforce/api/publications/{publication_id}/analytics`

- 权限：admin 全部团队；manager 仅被授权团队；员工与跨团队一律 404 `not_found`（与发布详情一致）。
- 任意 `status` 的发布均可查询（含 `superseded`）；只读，不写审计。
- 响应：

```json
{
  "publication": {
    "id": "pub__...",
    "version": 2,
    "period_start": "2026-12-07",
    "days": 7,
    "status": "published"
  },
  "cost": {
    "total": 1234.5,
    "hours": 56.0,
    "by_employee": [
      {
        "employee_id": "emp__...",
        "employee_no": "A001",
        "employee_name": "张三",
        "hours": 24.0,
        "hourly_cost": 22.0,
        "cost": 528.0
      }
    ],
    "by_date": [{ "date": "2026-12-07", "hours": 16.0, "cost": 352.0 }],
    "by_shift": [{ "shift_id": "morning", "hours": 56.0, "cost": 1234.5 }],
    "missing_hourly_cost": [
      { "employee_id": "emp__...", "employee_no": "A002", "employee_name": "李四" }
    ]
  },
  "coverage": {
    "basis": "shift_demand",
    "items": [
      { "date": "2026-12-07", "shift_id": "morning", "demand": 3, "assigned": 2, "gap": 1 }
    ],
    "total_gap": 1,
    "unconfigured_shifts": [],
    "overtime_warnings": [
      {
        "employee_id": "emp__...",
        "employee_no": "A001",
        "employee_name": "张三",
        "week_start": "2026-12-07",
        "hours": 44.0,
        "max_weekly_hours": 40.0
      }
    ]
  },
  "previous": {
    "publication_id": "pub__...",
    "version": 1,
    "cost_delta": -12.5,
    "hours_delta": 0.0,
    "total_gap_delta": 1
  }
}
```

排序：

- `by_employee`：`cost` 降序，其次 `employee_no` 升序；
- `by_date` / `by_shift`：`cost` 降序；
- `coverage.items`：`date` 升序、`shift_id` 升序；
- `overtime_warnings`：`week_start` 升序、`employee_no` 升序。

空态：无 assignment 时 `cost` 全 0、`missing_hourly_cost` 为空，`coverage.items` 仍按周期内每一天 × 每个班次列出（`assigned = 0`，`gap = demand`）。

## 5. 前端

- 待办页 `OperationsPage.vue` 团队卡片增加一行成本摘要：`本期成本 {total} · {hours}h`；`missing_hourly_cost_count > 0` 时追加「{n} 人未配置时薪」；`cost == null` 显示「暂无已发布班表」时不渲染该行。
- 组件 `CostCoveragePanel.vue`，props `publicationId`；挂在 `PublicationsPanel.vue` 详情统计行之后。
- 选中发布后随详情一起加载（一次额外请求）；`detailToken` 同款丢弃过期响应；失败显示中文错误并提供「重试」。
- 展示：
  - 摘要三块：本期人力成本（含总工时）、与上一版本成本差、覆盖缺口合计；
  - 缺口表：日期 / 班次 / 需求 / 已排 / 差值（正数红色标「缺口」，负数灰色标「超员」，0 显示「—」）；
  - 成本表：员工 / 工时 / 时薪 / 成本；
  - 提示行：未配置时薪人数、需求不可用班次、周工时超限条目、`basis == "interval_demand"` 说明。
- 纯函数 `frontend/src/views/workforce/costCoverageLogic.ts`：
  - `formatCost(value: number): string` → 2 位小数；
  - `costDeltaText(previous): string` → `null` 为「首个版本」，0 为「与上一版本持平」，否则「较上一版本 +12.50」；
  - `gapText(items): string` → 无缺口「无缺口」，否则「缺口 N 人班」；
  - `analyticsHints(cost, coverage): string[]` → 汇总缺失与预警提示。
- API：`getPublicationAnalytics(publicationId)`，复用现有请求层与 401 处理。
- 打印：成本区块不进入打印区域，保持现有「员工 × 日期」打印网格不变。

## 6. 错误语义

- 404 `not_found`：发布不存在、跨团队、员工访问。
- 200 空态：无 assignment、无上一版本、时薪为 0，均属正常，不报错。
- 500 `invalid_shift_time`：历史脏数据里 `start_time` / `end_time` 不是合法 `HH:MM`；记录 `logger.error`，fail-loud，不静默跳过该班次。
- 不新增 422（纯 GET）。

## 7. 测试

后端在 `workforce/tests/test_operations_api.py` 补充待办汇总成本用例：

1. 已有发布团队的 `cost` 与同版本 analytics 的 `cost` 完全一致（口径单一事实源）；
2. 无发布团队 `cost` 为 `null`；
3. `missing_hourly_cost_count` 计数正确；
4. 既有字段、排序、employee 403 语义不受影响；
5. 查询条数不随团队数增长：监听 `before_cursor_execute`，2 个团队与 5 个团队两次调用的新增 SELECT 次数均为 2。

后端新增 `workforce/tests/test_analytics_api.py`：

1. 权限：admin 任意团队 200；manager 本团队 200；他队 404；employee 404。
2. 工时与成本：白天班 `09:00–17:00` × 时薪 20 = 160；夜班 `22:00–06:00` 计 8h。
3. `hourly_cost == 0`：不计入 `total`，列入 `missing_hourly_cost`。
4. `by_employee` / `by_date` / `by_shift` 聚合值与排序。
5. 覆盖：`demand_by_weekday` 覆盖当周需求；`min_by_shift` 高于模板需求时取较大值；缺口与超员的正负号。
6. `interval_demand` 基准：`items` 为空、`basis = "interval_demand"`（分别由 `constraints` 与 `demand_intervals` 触发）。
7. 需求声明非法：班次进入 `unconfigured_shifts`，不参与缺口。
8. 周工时：完整自然周内超限报警；跨周期截断的周不报警（用低于 32h 的上限构造，确保守卫失效时测试必红）。
9. `previous`：取同周期低版本并给出正确差量；无上一版为 `null`。
10. `superseded` 版本可查询。
11. 无 assignment：全 0 且缺口按需求计。
12. 非法 `HH:MM`：500 `invalid_shift_time`。
13. 只读：调用前后 `audit_log` 无新增。

前端：

- `costCoverageLogic.test.ts` 覆盖四个纯函数；
- API 函数测试（含 401 与错误映射）；
- `npm run test:unit`、`npx vue-tsc --noEmit`、`npm run build` 通过。

## 8. 实施顺序

1. **commit 1**：`workforce/analytics.py` 成本口径 + analytics 接口 + 待办汇总 `cost` 字段 + 后端测试（TDD）。
2. **commit 2**：前端 API、纯函数、`CostCoveragePanel`、待办页成本摘要、测试、README。

每步先写失败测试；不新增依赖；既有接口只允许附加字段，不改变现有语义。