# SSA AI 模板向导 设计文档

**日期：** 2026-11-27
**状态：** 待评审
**关联：** 排班模板、工作台、LLM 解析、求解器

## 1. 目标

在工作台增加一个对话式入口：用户用自然语言描述业务，LLM 理解意图、按需追问，生成一份可确认、可保存、可直接排班的 `ScheduleProblem` 模板。

主要用户有两类，系统自适应：

- 业务人员：不熟悉排班术语，需要少量选择题式追问和强引导；
- 排班管理员：能一次给出长描述，系统应减少提问，直接出草稿。

成功标准：

- 新手 3–5 轮内得到可校验、可排班的草稿；
- 专家一次长描述即可得到草稿，最多 1 个确认问题；
- 用户确认后直接进入排班，不再被二次解析改写；
- 用户可随时转到现有表单/JSON 手动修改。

## 2. 非目标（首版不做）

- 服务端持久化对话与会话恢复；
- 流式输出、语音输入；
- 历史排班/Excel 自动导入；
- 完整试算后再确认（只用确定性校验器，避免等待）；
- 独立的新模板表或来源字段（保存时用名称前缀标识）。

## 3. 交互流程（工作台）

1. 模板下拉新增「AI 对话生成」。已选具体模板时，保持现有“需求文本 + 开始排班”流程，不进入向导。
2. 选择 AI 模式后，左侧保留模板预览，右侧打开对话面板。
3. 用户描述业务；系统每轮：
   - 代码检测信息缺口；
   - LLM 生成草稿与最多 3 个追问（优先给选项）；
   - 左侧实时刷新周期、班次、人员、维度、约束、特殊数据，并显示“还差 N 项”。
4. 用户可继续对话修改（如“夜班改成 2 人”），也可点「转手动编辑」进入现有表单。
5. 满足条件后点「确认并排班」：
   - 服务端强制校验 `ScheduleProblem` 与语义约束；
   - 可选「保存为模板」，默认名 `AI生成-<场景>-MMDD-HHmm`，可编辑；
   - 启动会话时携带已确认 problem 与 `problem_confirmed=true`，跳过解析与约束审核 gate，直接校验→求解；结果审核 gate 保留。
6. 保存与是否立即排班互不影响：不保存也能排班；保存后也可从模板库再次使用。

## 4. 后端设计

### 4.1 新增接口

`POST /v1/templates/assistant/next`（需登录）

请求：

```json
{
  "messages": [{"role": "user", "content": "我们是一家咖啡店，想给 8 个店员排班"}],
  "draft": null,
  "base_template": "chain_store"
}
```

- `messages`：最多 20 条，每条 1–2000 字符；
- `draft`：上一轮草稿，可为 null；
- `base_template`：可选，用户手动指定基准模板。

响应：

```json
{
  "reply": "还需要确认班次和营业时间。",
  "questions": [
    {"id": "shifts", "prompt": "门店每天开几班？", "options": ["两班", "三班", "自定义"], "allow_free_text": true}
  ],
  "draft": { "horizon": {}, "shifts": [], "employees": [], "constraints": [] },
  "gaps": [{"field": "shifts", "label": "班次", "blocking": true}],
  "assumptions": ["员工按 8 人生成占位编号 E01–E08，时薪使用行业默认值"],
  "ready": false,
  "validation": {"ok": false, "issues": [{"code": "no_shifts", "message": "至少需要一个班次"}]},
  "assistant_version": "1"
}
```

- `questions` 最多 3 条，服务端截断并按 `id` 去重；
- `ready=true` 必须同时满足：无 blocking gap 且 `validation.ok=true`；
- `validation` 复用 `validate_problem` 的结构化结果。

### 4.2 缺口检测（代码，非 LLM）

按顺序检测，只有 blocking 缺口会触发提问：

1. 周期：开始日期与天数（1–56）；
2. 班次：至少 1 个，起止时间有效，需求人数 > 0；
3. 人员：至少 1 人；若用户只给人数，允许生成占位员工并记入 `assumptions`；
4. 技能/维度可覆盖：每个班次的 `required_skills`、`requirements` 至少存在一名满足的员工；
5. 容量：总需求工时 ≤ 员工总可用工时（warning，不 blocking）；
6. 约束：rest、max hours 等缺失不 blocking，使用模板默认。

禁止 LLM 自行决定“信息是否足够”；它只负责措辞、选项与草稿内容。

### 4.3 LLM 输出与修复

- 结构化输出模型：`reply`、`questions[]`、`draft`、`assumptions[]`；
- 系统提示词要求：
  - 识别行业并选择基准模板；
  - 专家式长描述（≥200 字，或同时包含班次、人数、约束）直接出草稿，最多 1 个确认问题；
  - 问题给 2–4 个选项，允许自由输入；
  - 不重复已问问题，不询问非 blocking 字段；
  - 占位员工使用 `E01…`，默认时薪/周工时，并在 `assumptions` 说明；
  - 不编造用户未提供的维度键值；新增维度需在问题中确认。
- 草稿先过 `ScheduleProblem`，再调用约束校验；失败时把结构化错误回传 LLM 修复一次；仍失败返回 422 `assistant_draft_invalid`，前端提示转手动编辑。

### 4.4 启动会话的确认模式

`StartIn` 增加：

```python
problem: dict | None = None
problem_confirmed: bool = False
```

规则：

- `problem` 与 `template_id`/`scenario_id`/显式 `template` 互斥；
- `problem_confirmed=true` 时 `problem` 必填；
- `problem_confirmed=true` 与 `demand_curve=true` 互斥：需求曲线会改写 problem，必须走既有解析/覆盖流程；
- 服务端重新校验 problem，禁止直接信任前端；
- 初始 state 增加 `problem_confirmed`；为 true 时图路由为 `intake → validate → solve`，跳过 `parse` 与 `gate_constraints`；
- `requirement_text` 仍保存（取最后一条用户消息或“AI 生成模板”）用于审计；
- 结果审核 gate 保持现状。

### 4.5 保存模板

复用 `POST /v1/templates`：

- 名称默认 `AI生成-<场景>-MMDD-HHmm`，前端可改；
- 名称冲突返回现有 409，不自动改名；
- 保存内容为确认后的完整 payload；
- 不新增表或字段。

## 5. 前端设计

- `ScheduleView.vue`：模板下拉增加 `ai` 选项；`ai` 模式隐藏需求文本框，显示对话面板与预览。
- 新增：
  - `AiTemplatePanel.vue`：消息列表、问题选项、输入框、加载/错误态、确认/保存/转手动按钮；
  - `TemplateDraftPreview.vue`：周期、班次、人员、维度、约束摘要与校验问题列表；
  - `stores/assistant.ts`：messages、draft、questions、gaps、assumptions、loading；切换模板或离开页面时重置。
- 重构：把 `TemplatesPage.vue` 的编辑区抽成 `TemplateEditor.vue`，向导「转手动编辑」复用，避免两套表单。
- 确认按钮启用条件：`ready && validation.ok && !loading`；保存为可选勾选项，默认不保存。
- 错误展示：LLM 不可用、草稿非法、不可行分别给出可操作提示；不静默降级到规则解析。

## 6. 安全与可靠性

- 接口需登录；每用户 30 次/分钟限流（内存计数，沿用 auth 限流实现方式）。
- 不把 API Key 写入提示词、日志、响应；提示词只含业务文本与草稿。
- 限制 messages 数量、单条长度、draft 大小（例如 64KB），防止资源滥用。
- LLM 输出全部视为不可信：Pydantic + 语义校验 + 排班前二次校验。
- LLM 超时/格式错误：最多重试 1 次，仍失败返回 502 `assistant_upstream_error`；不自动改用规则解析。

## 7. 测试

### 7.1 单元/接口（离线，MockLlm）

- 缺口检测：各 blocking/warning 分支；
- 问题截断与去重、`ready` 判定；
- 非法草稿触发一次修复；修复失败返回 422；
- 专家模式判定边界（199/200 字）；
- `problem_confirmed` 路由：不调用 LLM 解析、跳过约束 gate、校验失败仍报错；
- 保存模板名称与冲突；
- 前端 store 与草稿预览/合并逻辑。

### 7.2 真实 LLM 集成测试（必须包含）

文件：`orchestrator/tests/test_assistant_real_llm.py`，pytest marker `llm`。

- 直接调用 `assistant` 服务函数 + `OpenAiLlm`，不依赖数据库/容器；
- 缺少 `SSA_LLM_API_KEY` / `DASHSCOPE_API_KEY` 时 `pytest.skip`；
- 默认 CI 用 `pytest -m "not llm"`；发布前/本地用 `pytest -m llm` 实际运行。

用例（断言结构，不断言具体文案）：

1. **新手提问**：输入“我们是一家咖啡店，想给店员排班” → 1–3 个问题、每个有问题选项或允许自由输入、`ready=false`；
2. **专家出稿**：一次给出 7 天、两班、6 人、工时与休息要求 → `ready=true` 或仅剩 1 个确认问题；draft 通过 `ScheduleProblem` 与语义校验；
3. **多轮补全**：新手输入 + 回答上一轮问题 → 缺口减少，最终可 ready；
4. **对话修改**：在草稿上说“晚班人数改成 3 人” → 对应班次需求变为 3，其他字段不丢失。

要求：

- 每个用例最多 2 次 LLM 调用，单次超时 60 秒；
- 失败时输出 LLM 原始结构化响应（脱敏）便于定位；
- 真实 LLM 测试只在显式 `-m llm` 时运行，不阻塞离线套件。

## 8. 评审重点（最可能出问题的地方）

1. LLM 只给人数不给名单时，占位员工的默认时薪/工时是否合理，是否明确告知用户；
2. 专家模式误判：长但缺关键信息时不能直接 `ready`；
3. LLM 返回重复问题、超过 3 问或空选项时，服务端是否正确收敛；
4. 用户确认后 `problem_confirmed` 必须跳过二次解析，但不能跳过 problem 校验；
5. 真实 LLM 输出不稳定时，修复一次仍失败是否给出可操作出口（转手动编辑）；
6. 保存模板冲突时不能静默覆盖，也不能丢失当前草稿。

## 9. 实施顺序

1. 后端：assistant 服务、prompt、缺口检测、MockLlm 测试；
2. 后端：`StartIn` 确认模式与图路由、保存复用、接口测试；
3. 前端：助手面板、草稿预览、`TemplateEditor` 抽取、store 测试；
4. 真实 LLM 集成测试（marker）、浏览器 E2E、文档与运维说明。
