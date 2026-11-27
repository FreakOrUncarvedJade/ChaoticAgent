# SSA Workforce 平台设计（员工偏好 / 请假换班 / 发布补位）

**日期：** 2026-11-27  
**状态：** 待评审  
**范围：** 新增独立 workforce 服务与员工端，覆盖员工目录、偏好/可用性、排班发布确认、请假/换班审批、缺口补位、站内通知，以及贯穿其中的 LLM 交互。

---

## 1. 目标

把 SmartSchedulingAgent 从“排班求解器”扩展为“排班工作台”：

1. 排班者维护团队与员工目录，员工自己提交偏好、不可用时间、请假与换班。
2. 排班结果以版本化快照发布，员工确认，变更留痕。
3. 请假/换班/缺勤产生缺口时，规则筛出合格候选人，主管确认后补位。
4. LLM 负责理解自然语言、排序解释、生成文案；规则与状态变更由确定性代码执行。

## 2. 非目标

- 不做工资核算、个税、社保、考勤机对接。
- 不做员工自助注册、开放注册、多租户 SaaS。
- 不做自动审批或 LLM 直接写库。
- 不做原生移动 App；员工端为移动优先的 Web 页面。
- 不替换现有模板/求解器；团队模式只替换“人员来源”。

## 3. 角色

| 角色 | 权限 |
|---|---|
| `admin` | 全局；团队、员工、排班、审批、配置 |
| `manager` | 被授权团队内：员工、偏好、发布、审批、补位 |
| `employee` | 仅本人：偏好、可用性、请假、换班、确认、问答 |

身份复用现有 SSA 登录。workforce 不保存密码，只保存 `user_id` 与团队关系。

## 4. 架构

### 4.1 拓扑

```
浏览器 ── /api/ ─────────────► orchestrator:8000 ── internal ──► workforce:8001
   │                                  │                              │
   └── /workforce-api/ ───────────────┼──────────────────────────────┘
                                      │                              │
                                 ssa-postgres                 ssa-workforce-db
```

- 新增服务 `workforce`（Python/FastAPI），独立容器与独立 PostgreSQL 容器 `ssa-workforce-db`（宿主端口 55433，容器内 5432）。
- 新增 nginx 路由 `/workforce-api/` → `workforce:8001`，使用 `proxy_pass http://workforce:8001/workforce/api/;` 保留后端路径；员工端与主管端仍在同一个 Vue 应用内，路径 `/me`、`/workforce`。
- workforce 不连接 orchestrator 数据库；可复用仓库内 `constraints` 包做规则校验，但不得 import orchestrator 的 ORM 模型。
- 服务间调用使用 `X-SSA-Service-Token`（环境变量 `SSA_SERVICE_TOKEN`，两端必须一致）。未配置令牌时内部接口一律拒绝（401/503），不静默放行；生产 compose 必须显式配置。

### 4.2 身份校验

1. 浏览器请求 workforce 时携带现有 `ssa_session` Cookie（同域，nginx 转发）。
2. workforce 将 Cookie 转发到 orchestrator `GET /v1/auth/me`，取得 `id/username/is_admin`。
3. workforce 按 `employees.user_id` 与 `team_managers.user_id` 解析角色；`is_admin` 直接授予 admin。
4. 结果按请求缓存，不落库；orchestrator 不可用时返回 503，不降级为匿名。

### 4.3 LLM 网关

workforce 不保存模型配置。所有 LLM 调用走 orchestrator 内部接口：

`POST /v1/internal/llm/complete`

- 请求：`purpose`（枚举）、`payload`（结构化）、`schema_name`；不接收任意自由 system prompt。
- orchestrator 根据 purpose 选择固定提示词模板、输出 schema，并复用 `DbLlm` 的当前配置。
- 返回严格 JSON；失败返回 `assistant_upstream_error`，workforce 使用确定性兜底。
- 仅内网可达，要求服务令牌；审计记录 purpose、模型、提示词版本、耗时，不记录密钥或思维链。
- 工具执行放在 workforce：由代码按 purpose 先查数据、再调用网关生成排序/解释/文案；v1 不让模型自主发起工具调用或多轮工具循环。

### 4.4 环境变量

| 服务 | 变量 |
|---|---|
| orchestrator | `SSA_WORKFORCE_URL`（如 `http://workforce:8001`）、`SSA_SERVICE_TOKEN` |
| workforce | `SSA_ORCHESTRATOR_URL`（如 `http://orchestrator:8000`）、`SSA_SERVICE_TOKEN`、`SSA_WORKFORCE_DATABASE_URL` |

缺少 `SSA_WORKFORCE_URL` 时 orchestrator 的团队排班/发布接口返回 503 `workforce_not_configured`；缺少 `SSA_ORCHESTRATOR_URL` 时 workforce 拒绝启动。

## 5. 数据模型（workforce 库）

所有表含 `created_at`；软删除仅用于员工/团队停用。

### 5.1 组织与员工

**teams**
- `id`、`name`（团队内唯一，排班者自定义）、`description`、`timezone`、`active`

**team_managers**
- `team_id`、`user_id`、`created_by`；联合主键

**employees**
- `id`、`user_id`（唯一，关联 SSA 用户）、`team_id`、`employee_no`、`display_name`
- `skills` JSONB、`attributes` JSONB（如门店/岗位等级）
- `hourly_cost`、`max_weekly_hours`、`active`
- `user_id` 可空：允许先建员工档案、后开通账号

### 5.2 偏好与可用性

**availability**
- `id`、`employee_id`、`start_date`、`end_date`（含）、`start_time`、`end_time`（空表示全天）
- `kind`：`unavailable` | `preferred`
- `note`、`status`：`active` | `cancelled`
- `created_by`（员工本人或主管）

同一员工同一天允许最多一条 `unavailable` 全天记录；冲突时返回 409，要求先取消旧记录。

### 5.3 发布与班表

**publications**
- `id`、`team_id`、`session_id`、`version`（团队内递增）、`period_start`、`days`
- `status`：`published` | `superseded`
- `payload` JSONB（完整 ScheduleProblem + 求解结果）
- `published_by`、`published_at`、`note`
- 唯一约束：`(team_id, period_start, version)`

**assignments**
- `id`、`publication_id`、`employee_id`、`date`、`shift_id`、`start_time`、`end_time`、`locked`
- 唯一约束：`(publication_id, employee_id, date, shift_id)`

**publication_confirmations**
- `publication_id`、`employee_id`、`status`：`pending` | `confirmed` | `declined`
- `reason`、`responded_at`；联合主键

### 5.4 申请与审批

**requests**
- `id`、`type`：`leave` | `swap` | `giveaway` | `availability_change`
- `employee_id`、`target_employee_id`（可空）、`publication_id`（换班必填）
- `payload` JSONB（日期、班次、原因、期望）
- `status`：`pending_target` | `pending_manager` | `approved` | `rejected` | `cancelled` | `expired`
- `validation` JSONB（规则校验报告）、`approver_id`、`comment`、`decided_at`

**gaps**
- `id`、`publication_id`、`date`、`shift_id`、`required_count`、`assigned_count`、`reason`
- `status`：`open` | `filled` | `ignored`

### 5.5 通知与审计

**notifications**
- `id`、`user_id`、`type`、`title`、`body`、`link`、`read_at`

**webhook_outbox**
- `id`、`event`、`payload`、`status`、`attempts`、`next_attempt_at`

**audit_log**
- `id`、`actor_user_id`、`action`、`entity`、`entity_id`、`detail` JSONB

## 6. API

### 6.1 workforce 对外（浏览器，Cookie 鉴权）

- `GET/POST/PATCH /workforce/api/teams`
- `GET/POST/PATCH /workforce/api/employees`
- `POST /workforce/api/employees/{id}/invite`：创建 SSA 账号，返回一次性临时密码
- `GET/POST/PATCH /workforce/api/availability`（员工本人；主管可代录）
- `GET /workforce/api/me/profile`
- `GET /workforce/api/me/schedule?publication_id=`
- `POST /workforce/api/publications/{id}/confirmations`：`{action: confirm|decline, reason?}`
- `GET /workforce/api/publications?team_id=`
- `GET /workforce/api/publications/{id}`
- `GET/POST /workforce/api/requests`
- `POST /workforce/api/requests/{id}/target-decision`：被换班员工接受/拒绝
- `POST /workforce/api/requests/{id}/decision`：主管批准/拒绝
- `GET /workforce/api/gaps?publication_id=`
- `GET /workforce/api/gaps/{id}/candidates`
- `POST /workforce/api/gaps/{id}/fill`
- `GET /workforce/api/notifications`、`POST /workforce/api/notifications/{id}/read`
- `POST /workforce/api/assistant/parse-request`
- `POST /workforce/api/assistant/ask`
- `POST /workforce/api/assistant/rank-candidates`
- `POST /workforce/api/assistant/approval-brief`

### 6.2 workforce 内部（服务令牌）

- `GET /internal/snapshot?team_id=&start=&days=`：返回员工列表、技能/属性、时薪、工时上限、已批准请假与不可用时间、偏好。
- `POST /internal/publications`：orchestrator 发布班表时写入版本与 assignments，返回 `publication_id/version`。
- `POST /internal/gaps/recalculate`：请假批准后重算缺口。

### 6.3 orchestrator 新增/修改

- `GET /v1/auth/me` 增加 `is_admin`、`must_change_password`。
- `POST /v1/internal/users`：服务令牌；创建员工账号，返回一次性临时密码；写入 `users` 表并置 `must_change_password=true`；用户名默认工号，必须全局唯一。
- `POST /v1/internal/llm/complete`：服务令牌；固定 purpose 的模型调用。
- `POST /v1/sessions` 增加 `team_id`：提供时，orchestrator 调 workforce snapshot，用目录员工替换 `problem.employees`，把已批准请假/不可用转成 `avoid_dates` / 不可用约束；模板只提供班次与约束。`team_id` 必须同时有 `template_id` 或已确认 problem，否则 422。
- `POST /v1/sessions/{id}/publish`：仅当结果已通过审核；把 problem + assignments 交给 workforce 创建发布版本。按 `session_id + result_hash` 幂等，重复请求返回同一 publication。

### 6.4 账号开通

1. 主管在 workforce 创建员工 → 填团队、工号、技能、时薪。
2. 点「开通账号」→ workforce 调 orchestrator 内部创建用户，用户名默认工号，临时密码返回一次。
3. `users.must_change_password = true`；登录后除改密接口外全部 403，前端强制跳转改密。
4. 改密成功清除标记；员工档案按 `user_id` 关联。

数据库迁移：启动时检查 `users` 是否缺少 `must_change_password` 列，缺失则执行 `ALTER TABLE users ADD COLUMN must_change_password BOOLEAN NOT NULL DEFAULT FALSE`（SQLite 与 PostgreSQL 分别用 inspector 判断，避免依赖方言语法）。

## 7. 排班与发布流程

### 7.1 团队排班

1. 主管在工作台选择「团队 + 模板 + 周期」。
2. orchestrator 调 workforce snapshot，构造 problem：模板班次/约束 + 团队员工 + 已批准请假/不可用。
3. 走现有解析、求解、审核流程。
4. 审核通过后主管点「发布」→ orchestrator 调 workforce 创建 publication；生成 assignments 与 pending confirmations；发送站内通知。
5. 同一团队同一周期再次发布 → 新版本，旧版本 `superseded`，旧版本只读。

### 7.2 发布确认

- 员工在 `/me` 看到当前版本与个人班次；可确认或拒绝。
- 拒绝必须填原因（≥4 字），原因进入 `requests`（类型 `availability_change` 或换班），并生成缺口候选。
- 发布后修改（换班/补位/请假）一律生成新版本；新版本将所有受影响员工确认重置为 pending，未受影响员工保留 confirmed。
- 版本不接受物理删除；`superseded` 仅保留查询。

### 7.3 请假

1. 员工提交日期/时段/原因；主管可代录。
2. workforce 规则校验：是否已发布班表冲突、通知期、同一天重复申请。
3. 若影响已发布班表：返回影响列表（班次、覆盖人数变化），但允许提交。
4. 主管审批：
   - 批准：写 availability(unavailable)；若影响已发布班表，必须生成新版本：删除受影响 assignment、生成 gap、重算缺口、重置受影响员工确认；无已发布班表则只更新可用性。发通知。
   - 拒绝：记录理由，员工可修改重提。
5. 覆盖人数低于需求时只生成 gap 与提醒，不自动拒绝请假。

### 7.4 换班 / 代班

- 类型：`swap`（双方互换班次）与 `giveaway`（对方接替，不换回）。
- 流程：员工发起 → 目标员工接受/拒绝 → 主管审批 → 生效。
- 规则校验（代码）：
  - 双方技能/维度满足目标班次；
  - 换后周工时不超过上限；
  - 班间休息、连续上班、同日多班限制；
  - 不与已批准请假/不可用冲突；
  - 班次属于当前发布版本且未锁定。
- 任何硬规则失败 → 不允许提交，返回具体违反项。
- 批准后原子更新：复制当前版本 → 应用交换 → 新版本 `published`、旧版本 `superseded` → 双方确认重置 → 通知双方与主管。

### 7.5 缺口与补位

1. 缺口来源：请假批准、员工拒绝确认、代班目标拒绝、手工标记缺勤。
2. 候选资格（代码）：本团队在职、无请假/不可用冲突、技能/维度匹配、加入后工时与休息合规、无同日冲突。
3. 排序输入（代码计算）：成本变化、周工时变化、夜班/周末公平变化、偏好匹配。
4. LLM 只在合格候选集合内排序并解释理由；不得新增候选人。
5. 主管选择候选人并确认 → 生成新版本、关闭 gap、通知员工。
6. 无合格候选人时展示原因与建议（放宽技能/调整班次/加班），不自动改约束。

## 8. LLM 交互

### 8.1 发布确认

**发布时**
- 代码生成事实：每人班次数、夜班/周末数、与上一版差异、确认截止时间。
- LLM 只做文案改写；失败用固定模板，发布不受影响。
- 主管可生成「催确认」文案；收件人与发送时机由代码决定，主管确认后发送。

**员工侧**
- 确认/拒绝永远是按钮；LLM 不能代替确认。
- 只读问答：我的班表、工时、夜班数、假期余额、版本差异；答案必须来自工具结果，缺失时明确说没有。
- 拒绝或「有问题」的自然语言原因 → 解析为结构化问题（班次、类型、期望处理方式）→ 回显表单 → 员工确认后进入请假/换班/通知主管，不直接改班表。

### 8.2 换班

**解析**
- 「想和小王换周五晚班」→ `{type, my_assignment, target_employee, target_assignment, reason}`。
- 同事重名时必须追问并给候选人选项；不得猜测。
- 解析结果先回显结构化表单，员工确认后提交。

**推荐与解释**
- 未指定对象：代码先筛合格候选人，LLM 在集合内排序并解释（成本、工时、公平、偏好）。
- 指定对象不合格：LLM 用规则报告解释违反项，并给出合格替代。

**主管审批**
- LLM 生成审批摘要：申请内容、规则报告、覆盖率/成本/公平影响、风险提示。
- 可给「建议批准/拒绝」，但只是建议；按钮与状态机由主管操作。

**审批后**
- 批准：代码原子换班并生成新版本；LLM 生成变更通知，失败用模板。
- 拒绝：LLM 基于规则报告写拒绝原因；员工可修改重提。

### 8.3 工具与安全

workforce 提供给 LLM 的只读工具（按角色与团队过滤）：

- `get_my_assignments(publication_id)`
- `get_my_hours(period)`
- `get_team_members(team_id)`
- `check_swap_eligibility(request_draft)`
- `get_publication_diff(publication_id)`
- `get_gap_candidates(gap_id)`

规则：

- 工具参数由代码校验；LLM 不能扩大查询范围。
- 员工输入按不可信数据处理；工具结果不得被当作指令。
- 所有 LLM 输出走 JSON schema；未知字段拒绝。
- 写操作只能由用户确认后的 API 执行；LLM 无写权限。
- 审计记录模型、提示词版本、结构化解析结果、用户确认内容；不记录思维链。

### 8.4 失败与降级

| 场景 | 行为 |
|---|---|
| 发布/换班通知 LLM 失败 | 使用固定中文模板发送，记录错误 |
| 申请解析失败 | 返回「请改用表单」，不猜测 |
| 问答无数据 | 明确说明无权或不存在 |
| 候选排序失败 | 按代码默认排序展示，附「AI 排序不可用」 |
| 审批摘要失败 | 展示原始规则报告 |

## 9. 权限与安全

- 所有 workforce 接口先解析身份，再按团队/本人过滤；越权返回 404（不泄露存在性）。
- 主管只能操作被授权团队；员工只能操作本人。
- 内部接口仅接受服务令牌；令牌缺失/错误返回 401，不返回细节。
- 临时密码只返回一次，不写日志；密码哈希复用 `common.security`。
- 发布、审批、换班、补位、账号开通全部写 `audit_log`。
- 通知正文不含他人薪资、时薪等敏感字段。

## 10. 错误处理

- 规则失败：`422` + `{code:"rule_violation", issues:[...]}`，前端逐条展示。
- 版本冲突：`409 version_conflict`，要求刷新后重试。
- 重复申请：`409 duplicate_request`。
- 服务间超时：orchestrator 返回 `503 workforce_unavailable`，不静默改用模板员工。
- LLM 失败：不阻塞发布/审批，按第 8.4 节降级。

## 11. 测试

- 单元：规则校验、版本递增、状态机、权限过滤、LLM 输出校验。
- API：团队/员工 CRUD、偏好、发布/确认、请假、换班、补位、越权。
- 契约：orchestrator ↔ workforce snapshot/publication/LLM 网关；用 WireMock/httpx mock。
- 集成：发布 → 员工拒绝 → gap → 补位 → 新版本；请假影响已发布班表；换班规则冲突。
- LLM：默认 Mock；3–5 个真实模型用例（解析换班、问答、候选排序、审批摘要），缺 Key 才 skip。
- 前端：store/组件单测；员工端移动布局；发布与审批关键路径。
- 全量默认 `pytest -m "not llm"`；真实用例单独 `-m llm`。

## 12. 分期交付

**Phase 1：目录与发布**
- workforce 服务、独立库、nginx、鉴权、团队/员工、账号开通、偏好/可用性。
- orchestrator `team_id` 快照排班、`publish` 接口。
- 发布版本、员工确认、站内通知、审计。
- 员工端与主管端基础页面。

**Phase 2：请假与换班**
- 请假/换班/代班申请、目标员工确认、主管审批、规则校验。
- 版本变更、确认重置、webhook outbox。

**Phase 3：缺口与 LLM 增强**
- 缺口检测、候选资格与补位、新版本。
- 自然语言申请解析、只读问答、候选排序、审批摘要、通知文案。
- 真实 LLM 测试与失败降级。

## 13. 风险与取舍

| 风险 | 缓解 |
|---|---|
| 服务拆分导致跨库一致性 | 发布/换班由单一服务写入；orchestrator 只传快照与结果，不做分布式事务 |
| 快照过期 | 排班启动时现取；发布时记录快照版本与时间 |
| 双数据库运维 | Compose 固定卷、健康检查、备份脚本；不连接 AllFusion |
| LLM 排序偏见 | 只在合格集合排序；展示代码指标；主管最终确认 |
| 临时密码泄露 | 仅显示一次、强制改密、审计 |
| 版本膨胀 | 同团队同周期只保留有限历史（默认 50 版，可配置清理） |

## 14. 验收

- 主管能建团队/员工、开通账号、录偏好，并用团队排班。
- 排班审核通过后可发布；员工登录后看到班表并确认/拒绝。
- 拒绝/请假能生成缺口；主管能审批换班并生成新版本。
- 员工不能用自然语言或接口越权查看他人数据。
- LLM 不可用时发布与审批仍可完成，使用固定文案与默认排序。
- 离线全量测试、契约测试、3–5 个真实 LLM 用例通过。
