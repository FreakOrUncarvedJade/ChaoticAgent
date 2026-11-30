# 自定义排班模板功能实现计划

## Context

当前「排班需求」表单只能从三个静态模板（call_center / hospital / chain_store）里选，模板内容写死在 `constraints/templates/*.json`，用户无法调整班次、人员、约束。目标：让登录用户创建/编辑/删除自定义模板（名称如 A/B/C），支持复制内置模板、导入/导出 JSON，并在排班页直接选用；编辑方式为表单为主 + 原始 JSON 兜底。

不修改 data_service 的场景存储（无更新/删除、内置 seed 行难区分）。改为在 orchestrator 侧新增独立表与认证接口，`create_all` 会在既有 PostgreSQL 中自动建新表，无需迁移脚本。

## 总体设计

### 数据模型（common/models.py）

```python
class ScheduleTemplate(Base):
    __tablename__ = "schedule_templates"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)      # tpl_xxx
    name: Mapped[str] = mapped_column(String(120))
    payload: Mapped[dict] = mapped_column(JSON, default=dict)          # ScheduleProblem JSON
    created_by: Mapped[str] = mapped_column(String(64), default="")    # 创建者用户名，仅展示
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

__table_args__ = (Index("ux_schedule_templates_name_lower", func.lower(name), unique=True),)
```

名称全局唯一（大小写不敏感）；所有登录用户可管理，`created_by` 只用于展示。

### 认证接口（新建 orchestrator/template_api.py，注册到 service.py）

前缀 `/v1/templates`，全部依赖 `auth.current_user`：

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/v1/templates` | 合并内置 3 个（`TEMPLATE_NAMES` + `load_template`，`source=builtin`、`read_only=true`、`id=name`）与数据库行（`source=custom`、`id=tpl_xxx`）；每项含 `stats:{shifts,employees,constraints,days}`、`updated_at`、`created_by` |
| GET | `/v1/templates/{id}` | 返回 `{id,name,source,read_only,payload,stats,updated_at}`；内置按 name 解析 |
| POST | `/v1/templates` | `{name,payload}` → 201；strip 后空名 422；与内置名冲突 409；`ScheduleProblem.model_validate` 失败转换为 `ValidationError(details={"errors": ...})`（422）；强制 `payload.template=name`；重名 `IntegrityError` → 409 |
| PUT | `/v1/templates/{id}` | 仅自定义；`{name?,payload?}`；改名同步 `payload.template`；冲突 409 |
| DELETE | `/v1/templates/{id}` | 仅自定义，204；内置返回 409 |
| POST | `/v1/templates/validate` | `{payload}` → `ScheduleProblem` 校验 + `constraints.validators.semantics.validate_problem`，返回 `{ok,issues,stats}` |

实现要点：
- `/validate` 路由声明在 `/{template_id}` 之前；
- 列表逐行容错：历史 payload 不合法时返回 `invalid:true, stats:null`，不整表 500；
- `POST/PUT` 不信任前端 `payload.template`，一律覆盖为模板名称。

### 启动会话（orchestrator/service.py）

- `StartIn` 新增 `template_id: str | None = None`；
- `start_session` 中：`template_id` 与 `scenario_id` 同时显式传入 → 422；`template_id` 与显式 `template` 同时传入 → 422（用 `model_fields_set` 判断，避免默认值误伤）；
- 查询 `ScheduleTemplate`：不存在 → 404；存在则校验 payload 并传入 `_load_problem` 的新可选参数 `preload: ScheduleProblem | None`，跳过 `load_template`，`demand_curve` 逻辑保持不变（含“已含 demand_intervals 则拒绝”）；
- 前端：自定义模板传 `template_id`，内置模板仍传 `template`。

### 前端

- 路由 `/settings/templates`，导航「排班模板」；
- `stores/templates.ts`：`items/loading`，`load()/detail(id)/create(body)/update(id,body)/remove(id)/validate(payload)`；
- `api/client.ts`：对应 typed 函数，`startSession` 增加 `template_id?`；
- `views/TemplatesPage.vue`：
  - 列表：内置（只读，操作=复制/导出）+ 自定义（编辑/复制/导出/删除），显示名称、班次/人数/约束数、创建者、更新时间；
  - 编辑器：名称、horizon(start/days)、班次表格（id/start/end/demand/required_skills/按周一~周日可选需求覆盖）、员工表格（id/skills/hourly_cost/max_weekly_hours/min_weekly_hours/unavailable/avoid_shifts）、约束列表（coverage、rest_between_shifts、max_weekly_hours、min_weekly_hours、max_one_shift_per_day、max_consecutive_days、skill_match、fairness、preference_satisfaction、required_day_off，参数按类型渲染）；
  - JSON 页签：`textarea` + 校验/格式化；JSON 为权威，切回表单解析失败则阻止切换；表单→JSON 仅覆盖已知路径并保留 `demand_intervals`、`prior_assignments`、`preferences.wanted_*` 等高级字段；
  - 复制=预填编辑器（名称追加「副本」）；导入=FileReader 解析后预填编辑器；导出=Blob 下载 `名称.json`；
  - 复制内置模板时提示内置 `horizon.start` 为固定日期，需按实际周期修改；
- `views/ScheduleView.vue`：模板下拉改为 optgroup「内置 / 自定义」，选中值形如 `builtin:call_center`、`custom:tpl_xxx`，开始排班时分别传 `template` 或 `template_id`；
- `stores/session.ts`：`start(requirementText, opts: {template?: string; template_id?: string})`。

### 测试策略

- 后端 TDD：`orchestrator/tests/test_template_api.py`，复用 `session` fixture 与登录 ASGI client 模式（参考 `test_auth_api.py` / `test_settings_api.py`）；
- 前端：新增 `src/utils/templatePayload.test.ts` 覆盖表单/JSON 合并往返、时间网格校验、字段保留；`npm run test:unit`；
- 全链路：pytest、ruff、前端 build、docker compose、浏览器验收。

## 任务拆分

### Task 1：数据表

**Files**
- Modify `common/models.py`（新增 `ScheduleTemplate`，导入 `Index`、`func`）
- Test `common/tests/test_models_template.py`（新建）

**Steps**
1. 写失败测试：创建一行、按小写重名插入触发 `IntegrityError`（用 SQLite 内存库）。
2. 实现模型与函数唯一索引。
3. `python -m pytest common/tests/test_models_template.py -v` 通过。
4. Commit：`feat: add schedule templates table`。

### Task 2：模板 CRUD 与校验接口

**Files**
- Create `orchestrator/template_api.py`
- Modify `orchestrator/service.py`（`from orchestrator import ..., template_api` + `app.include_router(template_api.router)`）
- Test `orchestrator/tests/test_template_api.py`

**Steps**
1. 写失败测试：
   - 未登录 GET → 401；
   - 列表含 3 个内置且 `read_only=true`；
   - 内置详情 payload 含 `shifts/employees/constraints`；
   - POST 空名 → 422；名称 `call_center` → 409；`start:"08:15"` 或重复 shift id → 422 且 `code=validation_error`；
   - POST 成功返回 `tpl_` 前缀，`payload.template` 被强制为名称；
   - 同名再次 POST → 409；PUT 改名冲突 → 409；PUT 内置 → 409；DELETE 内置 → 409；DELETE 自定义 → 204 且再 GET 404；
   - `POST /validate` 对合法 payload 返回 `ok=true`，容量不足时返回 `ok=false` 且有 issues。
2. 实现路由与错误转换（捕获 `PydanticValidationError` → `ValidationError`，`IntegrityError` → `ConflictError`）。
3. 运行上述测试通过。
4. Commit：`feat: add authenticated template crud and validation api`。

### Task 3：按模板启动排班

**Files**
- Modify `orchestrator/service.py`
- Test `orchestrator/tests/test_template_api.py`（追加）

**Steps**
1. 写失败测试：先用 API 创建模板 A，再 `POST /v1/sessions` 传 `template_id` → 202；`template_id+scenario_id` → 422；不存在的 `template_id` → 404；断言落库 `ScheduleSession.base_problem["template"] == "A"`。
2. 实现 `StartIn.template_id`、互斥校验、查询表、`_load_problem(..., preload=...)`。
3. 测试通过。
4. Commit：`feat: start scheduling sessions from custom templates`。

### Task 4：前端数据层与入口

**Files**
- Modify `frontend/src/api/client.ts`、`frontend/src/types.ts`、`frontend/src/stores/session.ts`、`frontend/src/router.ts`、`frontend/src/layouts/MainLayout.vue`
- Create `frontend/src/stores/templates.ts`

**Steps**
1. 增加类型：`ScheduleProblemPayload`（horizon/shifts/employees/constraints/demand_intervals?）、`TemplateItem`、`TemplateDetail`、`ValidationReport` 复用现有。
2. `client.ts`：`listTemplates/getTemplate/createTemplate/updateTemplate/deleteTemplate/validateTemplate`；`startSession` 增加 `template_id?`。
3. `templates.ts` store；`session.start` 改为 options 对象。
4. 路由与导航新增「排班模板」。
5. `npm run build` 通过。
6. Commit：`feat: add template api client, store and navigation`。

### Task 5：模板管理页面（表单 + JSON）

**Files**
- Create `frontend/src/views/TemplatesPage.vue`
- Create `frontend/src/utils/templatePayload.ts`
- Test `frontend/src/utils/templatePayload.test.ts`

**Steps**
1. 写 utils 测试（先失败）：`mergeFormIntoRaw` 保留未知字段；`validatePayload` 拒绝 `08:15` 与重复 id；`nextCopyName` 不重名。
2. 实现 utils。
3. 实现页面：列表、编辑器（基础信息 / 班次表 / 员工表 / 约束表 / JSON 页签）、复制/导入/导出、删除确认、全局 toast。
4. `npm run test:unit` 与 `npm run build` 通过。
5. Commit：`feat: add custom template management page`。

### Task 6：排班页接入自定义模板

**Files**
- Modify `frontend/src/views/ScheduleView.vue`、`frontend/src/stores/session.ts`

**Steps**
1. 挂载时加载模板列表；下拉分「内置 / 自定义」两组；
2. 开始排班按选择传 `template` / `template_id`；加载失败时退回内置模板并提示；
3. `npm run build` 通过；浏览器验证可选自定义模板并成功创建会话。
4. Commit：`feat: select custom templates on schedule form`。

### Task 7：全链路验证

1. `python -m pytest -q`；`python -m ruff check common constraints solver data_service evalsvc orchestrator scripts`。
2. `cd frontend; npm run test:unit; npm run build`。
3. `docker compose up -d --build`，确认 7 容器 healthy。
4. 浏览器 http://localhost:8080：
   - 登录后进入「排班模板」，复制内置模板 → 改名「A」、修改 horizon 与班次人数 → 校验 → 保存；
   - 导出 A.json，再导入并改名「B」保存；
   - 删除 B；尝试删除内置模板应被拒绝；
   - 回到工作台选择自定义模板 A，填写需求并开始排班，约束审核 gate 中的班次/员工与 A 一致；
   - 刷新后模板列表仍在。
5. 修复发现的问题并提交 `test: verify custom template flows end to end`。

## 验证清单

- [ ] 未登录访问 `/v1/templates` 返回 401；
- [ ] 内置模板只读，复制后可编辑保存；
- [ ] 非法 payload（08:15、重复 id、未知约束参数）返回 422 且前端可读错误；
- [ ] 同名/大小写不同名冲突返回 409；
- [ ] 用自定义模板开始排班，会话 `base_problem` 与模板内容一致；
- [ ] 导出→导入往返内容不丢字段；
- [ ] 深色模式下模板管理页样式正常；
- [ ] 后端全量测试、ruff、前端测试与构建全部通过。

## 已知限制

- 模板全局共享，名称全局唯一；不区分创建者权限。
- 内置模板日期固定（2026-12-07），复制后需手动改周期。
- 会话只快照当时的 `payload.template` 名称，模板后续改名不影响历史会话溯源。
- 高级字段（demand_intervals、prior_assignments、正向偏好等）仅能通过 JSON 页签编辑。
